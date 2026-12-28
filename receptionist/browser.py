"""Talk to Swagat from a web browser (Twilio Voice JavaScript SDK).

Nothing to set up by hand: on the first browser call the server creates (or reuses) a TwiML App that
points at /twiml?browser=1, and a short-lived API key for signing access tokens. Every browser call
then goes through exactly the same ConversationRelay path as a phone call.

Browser calls are free for the visitor and cheap for us, but public, so they are rate-limited per
visitor and per day, and cut off after a few minutes.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import defaultdict, deque

from .config import Settings

log = logging.getLogger("swagat.browser")

APP_NAME = "Swagat browser calls"
KEY_NAME = "swagat-browser"


class BrowserCalls:
    def __init__(self, settings: Settings):
        self.s = settings
        self._lock = threading.Lock()
        self._app_sid: str | None = None
        self._key: tuple[str, str] | None = None  # (sid, secret)
        self._per_ip: dict[str, deque] = defaultdict(deque)
        self._today: deque = deque()
        self._per_visitor: dict[str, int] = defaultdict(int)

    @property
    def available(self) -> bool:
        s = self.s
        return bool(s.twilio_account_sid and s.twilio_auth_token and s.public_host)

    # --- rate limits ----------------------------------------------------------------

    def allow(self, ip: str) -> str | None:
        """Return None if this visitor may start a call, else a short reason."""
        now = time.time()
        with self._lock:
            day = self._today
            while day and now - day[0] > 86400:
                day.popleft()
            if len(day) >= self.s.browser_calls_per_day:
                return "The demo has had a lot of calls today. Please try again tomorrow, or call the phone number."
            q = self._per_ip[ip]
            while q and now - q[0] > 3600:
                q.popleft()
            if len(q) >= self.s.browser_calls_per_ip_hour:
                return "You've tried a few calls already. Please wait a little before the next one."
            q.append(now)
            day.append(now)
        return None

    def may_call(self, caller: str) -> bool:
        """A token stays valid for a while, so also limit how many calls one visitor can place with it."""
        with self._lock:
            if len(self._per_visitor) > 5000:
                self._per_visitor.clear()
            self._per_visitor[caller] += 1
            return self._per_visitor[caller] <= self.s.browser_calls_per_visitor

    # --- Twilio setup ------------------------------------------------------------------

    def _client(self):
        from twilio.rest import Client

        return Client(self.s.twilio_account_sid, self.s.twilio_auth_token)

    def _ensure(self) -> None:
        with self._lock:
            if self._app_sid and self._key:
                return
            client = self._client()
            voice_url = f"https://{self.s.public_host}/twiml?browser=1"
            if not self._app_sid:
                apps = client.applications.list(friendly_name=APP_NAME, limit=5)
                if apps:
                    app = apps[0]
                    if app.voice_url != voice_url:
                        app.update(voice_url=voice_url, voice_method="POST")
                else:
                    app = client.applications.create(friendly_name=APP_NAME, voice_url=voice_url, voice_method="POST")
                self._app_sid = app.sid
            if not self._key:
                # A fresh signing key per server start; remove the ones earlier starts left behind.
                for old in client.keys.list(limit=50):
                    if old.friendly_name == KEY_NAME:
                        try:
                            old.delete()
                        except Exception:  # noqa: BLE001
                            log.warning("could not delete old key %s", old.sid)
                key = client.new_keys.create(friendly_name=KEY_NAME)
                self._key = (key.sid, key.secret)
            log.info("browser calling ready (app %s)", self._app_sid)

    def token(self) -> dict:
        """A 30-minute access token: the visitor can call Swagat, and Swagat can ring them back
        (that's how a visitor on the waitlist gets the call when a slot opens)."""
        from twilio.jwt.access_token import AccessToken
        from twilio.jwt.access_token.grants import VoiceGrant

        self._ensure()
        identity = "web-" + secrets.token_hex(8)
        key_sid, key_secret = self._key
        token = AccessToken(self.s.twilio_account_sid, key_sid, key_secret, identity=identity, ttl=1800)
        token.add_grant(VoiceGrant(outgoing_application_sid=self._app_sid, incoming_allow=True))
        return {"token": token.to_jwt(), "identity": identity}
