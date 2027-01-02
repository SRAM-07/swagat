"""Day-before reminder calls.

Every evening (REMINDER_HOUR, default 6 PM local) Swagat phones customers with an appointment the
next day: "Hi Ravi, reminding you about your haircut tomorrow at 6. Still coming?" They can confirm,
cancel or move it by voice. A cancellation frees the slot, which the waitlist then refills. If
nobody answers, an SMS reminder goes out instead. The owner can also press "Remind now" for any
booking on the dashboard.

Reminder states on a booking: NULL (not yet) -> calling -> confirmed | cancelled | rescheduled |
no_answer (SMS sent instead) | no_decision (hung up without saying).
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Callable

from .config import Business, Settings
from .guard import DailyCap
from .scheduling import now_local
from .store import Store

log = logging.getLogger("swagat.reminders")

# dialer(to, booking_ref) -> call SID. Swappable so tests run without Twilio.
Dialer = Callable[[str, str], str]


class Reminders:
    def __init__(self, biz: Business, settings: Settings, store: Store, notifier, dialer: Dialer | None = None,
                 cap: DailyCap | None = None):
        self.cap = cap or DailyCap("calls", settings.outbound_calls_per_day, settings.outbound_calls_per_number)
        self.biz, self.settings, self.store, self.notifier = biz, settings, store, notifier
        self.dialer = dialer or self._twilio_dialer
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="reminders")
        self.run_inline = False

    def _twilio_dialer(self, to: str, ref: str) -> str:
        from twilio.rest import Client

        s = self.settings
        if not to.startswith("+"):
            raise ValueError("no phone number to call")
        self.cap.use(to)
        call = Client(s.twilio_account_sid, s.twilio_auth_token).calls.create(
            to=to, from_=s.twilio_phone_number,
            url=f"https://{s.public_host}/twiml?reminder={ref}",
            status_callback=f"https://{s.public_host}/reminder-status?reminder={ref}",
            status_callback_event=["completed"],
            machine_detection="Enable", timeout=25, time_limit=300,
        )
        return call.sid

    # --- public API ---------------------------------------------------------

    def remind(self, ref: str, *, force: bool = False) -> bool:
        """Start a reminder call for one booking. Returns False if it was already reminded."""
        b = self.store.get_booking(ref)
        if not b or b["status"] != "booked" or b["phone"].startswith("client:"):
            return False    # booked from a browser demo: there is no phone to ring
        allowed = None if force else (None,)
        if not self.store.set_reminder(ref, "calling", only_if=allowed):
            return False
        if self.run_inline:
            self._dial(b)
        else:
            self._pool.submit(self._dial, b)
        return True

    def finished(self, ref: str, status: str) -> None:
        """Close a reminder that is still open (no answer, voicemail, hung up)."""
        if not self.store.set_reminder(ref, status, only_if=("calling",)):
            return
        log.info("reminder %s -> %s", ref, status)
        if status == "no_answer":
            b = self.store.get_booking(ref)
            if b and b["status"] == "booked":
                start = datetime.fromisoformat(b["start"])
                self.notifier.sms(b["phone"], f"{self.biz.name}: reminder, {b['service']} on {start:%a %d %b at %I:%M %p}. "
                                              f"Ref {b['ref']}. Call us to cancel or change.")

    def run_due(self) -> int:
        """Remind everyone booked for tomorrow who hasn't been reminded. Returns how many calls started."""
        tomorrow = (now_local(self.biz) + timedelta(days=1)).date().isoformat()
        started = 0
        for b in self.store.due_reminders(tomorrow):
            if self.remind(b["ref"]):
                started += 1
        return started

    async def loop(self) -> None:
        """Background task: once a day at REMINDER_HOUR, remind tomorrow's customers.

        Free hosting can sleep when idle; the dashboard's "Remind now" button works either way.
        """
        hour = self.settings.reminder_hour
        while True:
            try:
                now = now_local(self.biz)
                if hour <= now.hour < min(hour + 3, 21):  # a polite window, and catch up after a restart
                    n = await asyncio.to_thread(self.run_due)
                    if n:
                        log.info("started %d reminder calls", n)
            except Exception:  # noqa: BLE001
                log.exception("reminder loop failed")
            await asyncio.sleep(300)

    # --- internals ----------------------------------------------------------

    def _dial(self, b: dict) -> None:
        try:
            sid = self.dialer(b["phone"], b["ref"])
            log.info("reminder call to %s for %s (%s)", b["phone"], b["ref"], sid)
        except Exception:  # noqa: BLE001
            log.exception("reminder call for %s failed", b["ref"])
            self.finished(b["ref"], "no_answer")  # falls back to an SMS
