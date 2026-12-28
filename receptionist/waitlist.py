"""Waitlist auto-fill: when a slot frees up, Swagat phones waitlisted customers one by one until
someone takes it.

Flow: slot_freed() -> pick the earliest matching waitlist entry that has not been offered this slot
-> create an offer -> place an outbound call whose TwiML points at /twiml?offer=<id>. The call is a
normal Swagat conversation that opens with the offer. accept_offer / decline_offer (tools), the
end of the call, or Twilio's status callback (no answer, busy, voicemail) close the offer, and any
outcome other than "accepted" moves on to the next person.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from typing import Callable

from .config import Business, Settings
from .guard import DailyCap
from .scheduling import is_free, now_local
from .store import Store

log = logging.getLogger("swagat.waitlist")

MAX_OFFERS_PER_SLOT = 3          # never ring more than three people for one freed slot
MIN_LEAD = timedelta(minutes=30)  # too late to fill a slot that starts sooner than this
STUCK_AFTER = timedelta(minutes=7)  # calls are capped at 5 minutes: an offer still open after this was lost

# dialer(to, offer_id) -> call SID. Swappable so tests run without Twilio.
Dialer = Callable[[str, int], str]


def _in_window(entry: dict, start: datetime) -> bool:
    t = start.time()
    if entry.get("earliest") and t < time.fromisoformat(entry["earliest"]):
        return False
    if entry.get("latest") and t > time.fromisoformat(entry["latest"]):
        return False
    return True


class Waitlister:
    def __init__(self, biz: Business, settings: Settings, store: Store, notifier, dialer: Dialer | None = None,
                 cap: DailyCap | None = None, biz_id: str = "", on_event: Callable[[str], None] | None = None):
        self.biz_id = biz_id        # set for visitor-made demo businesses, so the call finds its way back
        self.cap = cap or DailyCap("calls", settings.outbound_calls_per_day, settings.outbound_calls_per_number)
        self.on_event = on_event or (lambda event: None)
        self.biz, self.settings, self.store, self.notifier = biz, settings, store, notifier
        self.dialer = dialer or self._twilio_dialer
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="waitlist")
        self.run_inline = False  # tests flip this to dial synchronously

    # --- dialling -----------------------------------------------------------

    def _twilio_dialer(self, to: str, offer_id: int) -> str:
        from twilio.rest import Client

        s = self.settings
        in_browser = to.startswith("client:")
        if self.biz_id and not in_browser:
            raise ValueError("demo businesses only ring browsers, never phone numbers")
        self.cap.use(to)
        query = f"offer={offer_id}" + (f"&biz={self.biz_id}" if self.biz_id else "")
        # Don't pitch the slot to a voicemail box. A browser has none, and skipping the check is faster.
        extra = {} if in_browser else {"machine_detection": "Enable"}
        client = Client(s.twilio_account_sid, s.twilio_auth_token)
        call = client.calls.create(
            to=to, from_=s.twilio_phone_number,
            url=f"https://{s.public_host}/twiml?{query}",
            status_callback=f"https://{s.public_host}/offer-status?{query}",
            status_callback_event=["completed"],
            timeout=50 if in_browser else 25, time_limit=300, **extra,
        )
        return call.sid

    def _submit(self, fn, *args) -> None:
        if self.run_inline:
            fn(*args)
        else:
            self._pool.submit(fn, *args)

    # --- public API ---------------------------------------------------------

    def slot_freed(self, start: datetime, minutes: int) -> None:
        """Call after a booking is cancelled or moved. Returns immediately."""
        self._submit(self._offer_next, start, minutes)

    def offer_finished(self, offer_id: int, status: str) -> None:
        """Close an offer that is still ringing/talking. Anything but acceptance tries the next person."""
        if not self.store.finish_offer(offer_id, status):
            return  # already closed by a tool, the call end or the status callback
        log.info("offer %s -> %s", offer_id, status)
        self.on_event(status)
        if status != "accepted":
            offer = self.store.get_offer(offer_id)
            self._submit(self._offer_next, datetime.fromisoformat(offer["slot_start"]), offer["slot_minutes"])

    def close_stuck(self) -> int:
        """Close offers whose call ended without us hearing about it, so the slot isn't held forever."""
        cutoff = (now_local(self.biz) - STUCK_AFTER).isoformat()
        stuck = [o for o in self.store.recent_offers(100) if o["status"] == "calling" and o["updated_at"] < cutoff]
        for o in stuck:
            self.offer_finished(o["id"], "no_answer")
        return len(stuck)

    def describe_offer(self, offer_id: int) -> dict | None:
        """Everything the call needs: the offer, the person and the slot."""
        offer = self.store.get_offer(offer_id)
        if not offer:
            return None
        entry = self.store.get_waitlist(offer["waitlist_id"])
        return {**offer, "entry": entry, "start": datetime.fromisoformat(offer["slot_start"])}

    # --- internals ----------------------------------------------------------

    def _offer_next(self, start: datetime, minutes: int) -> None:
        try:
            now = now_local(self.biz)
            if start - now < MIN_LEAD:
                log.info("slot %s starts too soon to fill", start)
                return
            slot_key = start.isoformat()
            previous = self.store.offers_for_slot(slot_key)
            if any(o["status"] in {"calling", "accepted"} for o in previous):
                return  # someone is already being offered this slot, or took it
            if len(previous) >= MAX_OFFERS_PER_SLOT:
                log.info("slot %s: offered to %d people already, giving up", start, len(previous))
                return
            tried = {o["waitlist_id"] for o in previous}
            for entry in self.store.waiting_on_day(start.date().isoformat()):
                if entry["id"] in tried or not _in_window(entry, start):
                    continue
                if not is_free(self.biz, self.store, start, entry["minutes"]):
                    continue
                offer = self.store.create_offer(waitlist_id=entry["id"], slot_start=slot_key, slot_minutes=minutes)
                log.info("slot %s: offering to %s (%s), offer %s", start, entry["customer_name"], entry["phone"], offer["id"])
                self.on_event("calling")
                try:
                    sid = self.dialer(entry["phone"], offer["id"])
                    self.store.set_offer_call(offer["id"], sid)
                except Exception:  # noqa: BLE001
                    log.exception("could not call %s", entry["phone"])
                    self.offer_finished(offer["id"], "failed")
                return
            log.info("slot %s: nobody on the waitlist fits", start)
        except Exception:  # noqa: BLE001 - background work must never crash the server
            log.exception("waitlist offer failed")
