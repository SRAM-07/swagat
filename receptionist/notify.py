"""Side channels: SMS through Twilio and an optional Google Sheets mirror.

Every method here is best effort. A failed SMS or sheet write is logged and never breaks the call.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .config import Settings
from .guard import DailyCap, OverLimit

log = logging.getLogger("swagat.notify")


class Notifier:
    def __init__(self, settings: Settings):
        self.s = settings
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="notify")
        self._cap = DailyCap("texts", settings.sms_per_day, settings.sms_per_number)
        self._twilio = None
        self._sheet = None
        if settings.twilio_account_sid and settings.twilio_auth_token:
            from twilio.rest import Client

            self._twilio = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        if settings.google_sheet_id and settings.google_service_account_file:
            try:
                import gspread

                gc = gspread.service_account(filename=settings.google_service_account_file)
                self._sheet = gc.open_by_key(settings.google_sheet_id)
            except Exception:  # noqa: BLE001 - optional feature
                log.exception("Google Sheets mirror disabled: could not open the sheet")

    # --- SMS --------------------------------------------------------------

    def _send_sms_sync(self, to: str, body: str) -> None:
        if not (self.s.send_sms and self._twilio and self.s.twilio_phone_number and to and to.startswith("+")):
            log.info("SMS skipped (not configured) to=%s body=%r", to, body)
            return
        try:
            self._cap.use(to)
            msg = self._twilio.messages.create(from_=self.s.twilio_phone_number, to=to, body=body)
            log.info("SMS sent sid=%s to=%s", msg.sid, to)
        except OverLimit as e:
            log.warning("SMS to %s not sent: %s", to, e)
        except Exception:  # noqa: BLE001
            log.exception("SMS to %s failed", to)

    def sms(self, to: str, body: str) -> None:
        """Send in the background so the caller never waits for it."""
        self._pool.submit(self._send_sms_sync, to, body)

    def sms_owner(self, body: str) -> None:
        if self.s.owner_phone:
            self.sms(self.s.owner_phone, body)

    # --- Google Sheets ----------------------------------------------------

    def _append_row_sync(self, tab: str, header: list[str], row: list) -> None:
        if not self._sheet:
            return
        try:
            import gspread

            try:
                ws = self._sheet.worksheet(tab)
            except gspread.WorksheetNotFound:
                ws = self._sheet.add_worksheet(title=tab, rows=1000, cols=len(header))
                ws.append_row(header)
            ws.append_row([str(v) for v in row], value_input_option="USER_ENTERED")
        except Exception:  # noqa: BLE001
            log.exception("Sheet write to %s failed", tab)

    def sheet_row(self, tab: str, header: list[str], row: list) -> None:
        self._pool.submit(self._append_row_sync, tab, header, row)

    def booking_changed(self, action: str, b: dict) -> None:
        self.sheet_row(
            "Bookings",
            ["Logged at", "Action", "Ref", "Name", "Phone", "Service", "Start", "Minutes", "Language"],
            [datetime.now().isoformat(timespec="seconds"), action, b["ref"], b["customer_name"], b["phone"],
             b["service"], b["start"], b["minutes"], b.get("language") or ""],
        )

    def message_taken(self, m: dict) -> None:
        self.sheet_row(
            "Messages",
            ["Logged at", "Name", "Phone", "Urgent", "Message"],
            [m["created_at"], m["caller_name"], m["phone"], "yes" if m["urgent"] else "no", m["message"]],
        )


class QuietNotifier:
    """For demo sandboxes: never texts anyone and never writes to the sheet."""

    quiet = True

    def sms(self, to: str, body: str) -> None:
        log.info("sandbox: SMS not sent to %s", to)

    def sms_owner(self, body: str) -> None:
        pass

    def booking_changed(self, action: str, b: dict) -> None:
        pass

    def message_taken(self, m: dict) -> None:
        pass
