"""Opening hours and free-slot logic. All times are naive local times in the business time zone."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from .config import DAYS, Business
from .store import Store


def now_local(biz: Business) -> datetime:
    return datetime.now(biz.tz).replace(tzinfo=None, second=0, microsecond=0)


def opening_window(biz: Business, day: date) -> tuple[datetime, datetime] | None:
    hours = biz.hours.get(DAYS[day.weekday()])
    if not hours:
        return None
    return datetime.combine(day, hours[0]), datetime.combine(day, hours[1])


def _overlaps(a_start: datetime, a_min: int, b_start: datetime, b_min: int) -> bool:
    return a_start < b_start + timedelta(minutes=b_min) and b_start < a_start + timedelta(minutes=a_min)


def is_free(biz: Business, store: Store, start: datetime, minutes: int) -> bool:
    """True if fewer than `capacity` bookings overlap [start, start+minutes)."""
    end = start + timedelta(minutes=minutes)
    taken = 0
    for b in store.bookings_between(start, end):
        if _overlaps(start, minutes, datetime.fromisoformat(b["start"]), b["minutes"]):
            taken += 1
    return taken < biz.capacity


def check_slot(biz: Business, store: Store, start: datetime, minutes: int, now: datetime) -> str | None:
    """Return None if the slot can be booked, otherwise a short reason."""
    if start < now + timedelta(minutes=15):
        return "that time has already passed or is too soon"
    if start.date() > now.date() + timedelta(days=biz.booking_window_days):
        return f"we only take bookings up to {biz.booking_window_days} days ahead"
    window = opening_window(biz, start.date())
    if not window:
        return f"we are closed on {DAYS[start.weekday()].title()}"
    open_at, close_at = window
    if start < open_at or start + timedelta(minutes=minutes) > close_at:
        return f"that is outside our hours, which are {open_at:%I:%M %p} to {close_at:%I:%M %p} that day"
    if (start - open_at).total_seconds() % (biz.slot_minutes * 60):
        return f"appointments start every {biz.slot_minutes} minutes"
    if not is_free(biz, store, start, minutes):
        return "that slot is already full"
    return None


def free_slots(biz: Business, store: Store, day: date, minutes: int, now: datetime,
               after: datetime | None = None, limit: int = 6) -> list[datetime]:
    """Bookable start times on `day`, spread across the day so the caller hears real choices."""
    window = opening_window(biz, day)
    if not window:
        return []
    open_at, close_at = window
    t = open_at
    found: list[datetime] = []
    while t + timedelta(minutes=minutes) <= close_at:
        if (after is None or t >= after) and check_slot(biz, store, t, minutes, now) is None:
            found.append(t)
        t += timedelta(minutes=biz.slot_minutes)
    if len(found) <= limit:
        return found
    # Pick evenly spaced options (morning, afternoon, evening) instead of the first few.
    step = (len(found) - 1) / (limit - 1)
    return [found[round(i * step)] for i in range(limit)]


def next_open_days(biz: Business, start: date, count: int = 3) -> list[date]:
    days, d = [], start
    while len(days) < count and d <= start + timedelta(days=biz.booking_window_days):
        if opening_window(biz, d):
            days.append(d)
        d += timedelta(days=1)
    return days
