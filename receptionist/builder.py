"""Create your own receptionist in 60 seconds.

A visitor describes their business in a sentence or two ("Smile Dental, Koramangala, cleaning ₹800
30 min, open 9 to 6, closed Sunday"). Gemini turns it into a business profile, the code cleans and
bounds it, and the visitor can talk to their own receptionist straight away from the browser.

Custom businesses are demo sandboxes: they live in memory with their own empty calendar, are
forgotten after a while, and never place outbound calls.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict, defaultdict, deque
from datetime import time as dtime
from typing import Awaitable, Callable

from .config import DAYS, Business, business_from_dict
from .store import Store

log = logging.getLogger("swagat.builder")

MAX_BUSINESSES = 200
TTL_SECONDS = 2 * 86400

# make_profile(description) -> dict (raw, untrusted). Swappable so tests run without Gemini.
ProfileMaker = Callable[[str], Awaitable[dict]]

PROFILE_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Business name. Invent a fitting one only if none is given."},
        "type": {"type": "string", "description": "Short kind of business, e.g. 'dental clinic', 'unisex salon'."},
        "address": {"type": "string", "description": "Area and city if given, else the city or ''."},
        "capacity": {"type": "integer", "description": "How many customers can be served at once (chairs, doctors). Default 1."},
        "slot_minutes": {"type": "integer", "description": "Booking grid in minutes, usually 15 or 30."},
        "hours": {
            "type": "object",
            "description": "Opening hours per weekday as 'HH:MM-HH:MM' (24h) or 'closed'.",
            "properties": {d: {"type": "string"} for d in DAYS},
            "required": DAYS,
        },
        "services": {
            "type": "array",
            "description": "2 to 8 bookable services. Use the prices and durations given; otherwise sensible Indian prices in rupees.",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "minutes": {"type": "integer"}, "price": {"type": "integer"}},
                "required": ["name", "minutes", "price"],
            },
        },
        "faqs": {
            "type": "array",
            "description": "2 to 4 short questions callers ask, answered only from facts in the description.",
            "items": {"type": "object", "properties": {"q": {"type": "string"}, "a": {"type": "string"}}, "required": ["q", "a"]},
        },
    },
    "required": ["name", "type", "hours", "services"],
}

PROFILE_PROMPT = """Turn this description of a small business in India into a booking profile for its phone receptionist.
Use only what the description says; fill gaps with ordinary defaults for that kind of business.
Description:
\"\"\"{description}\"\"\""""


def gemini_profile_maker(client, model: str, fallbacks: list[str] | None = None) -> ProfileMaker:
    models = [model] + [m for m in (fallbacks or []) if m and m != model]

    async def _make(description: str) -> dict:
        from google.genai import types

        from .agent import call_with_fallback

        response = await call_with_fallback(models, lambda m: client.aio.models.generate_content(
            model=m,
            contents=PROFILE_PROMPT.format(description=description),
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_json_schema=PROFILE_SCHEMA, temperature=0.3,
                max_output_tokens=1500,
            ),
        ))
        return json.loads(response.text)

    return _make


def _clean_text(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _clean_hours(raw) -> dict:
    hours = {}
    for day in DAYS:
        v = str((raw or {}).get(day, "closed")).strip().lower().replace("–", "-").replace(" ", "")
        m = re.fullmatch(r"(\d{1,2}):?(\d{2})?-(\d{1,2}):?(\d{2})?", v)
        if not m:
            hours[day] = "closed"
            continue
        h1, m1, h2, m2 = int(m[1]), int(m[2] or 0), int(m[3]), int(m[4] or 0)
        try:
            start, end = dtime(min(h1, 23), min(m1, 59)), dtime(min(h2, 23), min(m2, 59))
        except ValueError:
            hours[day] = "closed"
            continue
        hours[day] = f"{start:%H:%M}-{end:%H:%M}" if start < end else "closed"
    if all(h == "closed" for h in hours.values()):  # never produce a business that is always shut
        hours = {d: ("closed" if d == "sunday" else "10:00-19:00") for d in DAYS}
    return hours


def clean_profile(raw: dict) -> dict:
    """Bound everything the model produced, so a profile can never break scheduling or the prompt."""
    services = []
    for s in (raw.get("services") or [])[:8]:
        name = _clean_text(s.get("name"), 40)
        if not name or any(name.lower() == x["name"].lower() for x in services):
            continue
        minutes = int(s.get("minutes") or 30)
        services.append({"name": name, "minutes": max(10, min(240, round(minutes / 5) * 5)),
                         "price": max(0, min(200000, int(s.get("price") or 0)))})
    if not services:
        services = [{"name": "Appointment", "minutes": 30, "price": 0}]
    slot = int(raw.get("slot_minutes") or 30)
    return {
        "name": _clean_text(raw.get("name"), 60) or "My Business",
        "type": _clean_text(raw.get("type"), 40) or "business",
        "address": _clean_text(raw.get("address"), 100),
        "landmark": "",
        "timezone": "Asia/Kolkata",
        "capacity": max(1, min(10, int(raw.get("capacity") or 1))),
        "slot_minutes": 15 if slot <= 20 else 30,
        "booking_window_days": 14,
        "hours": _clean_hours(raw.get("hours")),
        "services": services,
        "faqs": [{"q": _clean_text(f.get("q"), 120), "a": _clean_text(f.get("a"), 240)}
                 for f in (raw.get("faqs") or [])[:4] if f.get("q") and f.get("a")],
        "owner_name": "the owner",
    }


class Sandbox:
    """One visitor-made business: its profile and its own in-memory calendar."""

    def __init__(self, sid: str, profile: dict):
        self.id = sid
        self.profile = profile
        self.biz: Business = business_from_dict(profile)
        self.store = Store(":memory:", tz=self.biz.tz)
        self.created = time.time()


class Builder:
    def __init__(self, make_profile: ProfileMaker | None, per_ip_hour: int = 5):
        self.make_profile = make_profile
        self.per_ip_hour = per_ip_hour
        self._items: OrderedDict[str, Sandbox] = OrderedDict()
        self._lock = threading.Lock()
        self._per_ip: dict[str, deque] = defaultdict(deque)

    def allow(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            q = self._per_ip[ip]
            while q and now - q[0] > 3600:
                q.popleft()
            if len(q) >= self.per_ip_hour:
                return False
            q.append(now)
            return True

    async def create(self, description: str) -> Sandbox:
        if not self.make_profile:
            raise RuntimeError("profile generation is not configured")
        description = _clean_text(description, 1200)
        if len(description) < 10:
            raise ValueError("Tell me a little more: the business name, what you offer and your hours.")
        profile = clean_profile(await self.make_profile(description))
        box = Sandbox("b" + secrets.token_hex(4), profile)
        with self._lock:
            self._items[box.id] = box
            now = time.time()
            for key in [k for k, v in self._items.items() if now - v.created > TTL_SECONDS]:
                self._items.pop(key, None)
            while len(self._items) > MAX_BUSINESSES:
                self._items.popitem(last=False)
        log.info("created sandbox %s: %s", box.id, profile["name"])
        return box

    def get(self, sid: str | None) -> Sandbox | None:
        if not sid or not re.fullmatch(r"b[0-9a-f]{8}", sid):
            return None
        with self._lock:
            return self._items.get(sid)
