"""Guards for a public phone demo: who may connect, how often, and how much it may cost.

Signature checks prove a request came from Twilio. They don't stop someone from using the app itself to
run up a bill (traffic pumping), so every outbound call and SMS also passes a daily and a per-number cap.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from collections import OrderedDict, defaultdict, deque

# What Twilio sends as "From" when the caller hides their number. Several strangers can share these.
HIDDEN_NUMBERS = {"", "anonymous", "unknown", "restricted", "private", "unavailable",
                  "+266696687", "+7378742833", "+2562533", "+8656696", "+86282452253"}


def caller_identity(number: str, call_sid: str) -> str:
    """The number we key bookings on. Hidden numbers get a one-call identity, so that two people who
    withhold their number can never see or change each other's bookings."""
    n = (number or "").strip()
    return f"hidden:{call_sid}" if n.lower() in HIDDEN_NUMBERS else n


def can_ring(number: str) -> bool:
    """True if we are able to call this person back (a phone number, or a browser on our page)."""
    return number.startswith("+") or number.startswith("client:web-")


def client_ip(headers, fallback: str) -> str:
    """The visitor's address for rate limits. The first X-Forwarded-For entry is whatever the visitor
    typed, so use the one added by the proxy in front of us."""
    if os.getenv("RENDER") and headers.get("cf-connecting-ip"):
        return headers["cf-connecting-ip"].strip()
    chain = [p.strip() for p in (headers.get("x-forwarded-for") or "").split(",") if p.strip()]
    return chain[-1] if chain else fallback


class OverLimit(RuntimeError):
    """Raised instead of placing a call or sending a text that is over the cap."""


class DailyCap:
    """At most `total` uses a day, and at most `each` for any one phone number."""

    def __init__(self, what: str, total: int, each: int):
        self.what, self.total, self.each = what, total, each
        self._all: deque = deque()
        self._per: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def use(self, number: str) -> None:
        cutoff = time.time() - 86400
        with self._lock:
            mine = self._per[number]
            for q in (self._all, mine):
                while q and q[0] < cutoff:
                    q.popleft()
            if len(self._all) >= self.total:
                raise OverLimit(f"daily limit of {self.total} {self.what} reached")
            if len(mine) >= self.each:
                raise OverLimit(f"limit of {self.each} {self.what} a day to one number reached")
            now = time.time()
            self._all.append(now)
            mine.append(now)


class CallKeys:
    """One-time keys that tie a ConversationRelay WebSocket to the signed /twiml request that opened it."""

    def __init__(self, keep: int = 500):
        self._keys: OrderedDict[str, str] = OrderedDict()
        self._keep = keep
        self._lock = threading.Lock()

    def issue(self, call_sid: str) -> str:
        key = secrets.token_urlsafe(18)
        with self._lock:
            self._keys[call_sid] = key
            while len(self._keys) > self._keep:
                self._keys.popitem(last=False)
        return key

    def redeem(self, call_sid: str, key: str) -> bool:
        with self._lock:
            expected = self._keys.pop(call_sid, None)
        return bool(expected) and secrets.compare_digest(expected.encode(), str(key).encode())
