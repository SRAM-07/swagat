"""Settings from environment variables and the business profile from business.yaml."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

load_dotenv()

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


@dataclass
class Service:
    name: str
    minutes: int
    price: int


@dataclass
class Business:
    name: str
    type: str
    address: str
    landmark: str
    tz: ZoneInfo
    capacity: int
    slot_minutes: int
    booking_window_days: int
    hours: dict[str, tuple[time, time] | None]
    services: list[Service]
    faqs: list[dict[str, str]]
    owner_name: str = "the owner"

    def find_service(self, name: str) -> Service | None:
        wanted = name.strip().lower()
        for s in self.services:
            if s.name.lower() == wanted:
                return s
        # Loose match, so "haircut for men" or "colour" still work.
        words = set(wanted.replace("(", " ").replace(")", " ").split())
        best, best_score = None, 0
        for s in self.services:
            score = len(words & set(s.name.lower().replace("(", " ").replace(")", " ").split()))
            if score > best_score:
                best, best_score = s, score
        return best


def _parse_hours(raw: dict) -> dict[str, tuple[time, time] | None]:
    hours: dict[str, tuple[time, time] | None] = {}
    for day in DAYS:
        value = (raw or {}).get(day)
        if not value or str(value).lower() == "closed":
            hours[day] = None
            continue
        start, end = str(value).split("-")
        hours[day] = (time.fromisoformat(start.strip()), time.fromisoformat(end.strip()))
    return hours


def load_profile(path: str | Path | None = None) -> dict:
    path = Path(path or os.getenv("BUSINESS_FILE", Path(__file__).parent.parent / "business.yaml"))
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_business(path: str | Path | None = None) -> Business:
    return business_from_dict(load_profile(path))


def business_from_dict(data: dict) -> Business:
    return Business(
        name=data["name"],
        type=data.get("type", "business"),
        address=data.get("address", ""),
        landmark=data.get("landmark", ""),
        tz=ZoneInfo(data.get("timezone", "Asia/Kolkata")),
        capacity=int(data.get("capacity", 1)),
        slot_minutes=int(data.get("slot_minutes", 30)),
        booking_window_days=int(data.get("booking_window_days", 14)),
        hours=_parse_hours(data.get("hours", {})),
        services=[Service(s["name"], int(s["minutes"]), int(s.get("price", 0))) for s in data.get("services", [])],
        faqs=data.get("faqs", []),
        owner_name=data.get("owner_name", "the owner"),
    )


def _flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    # Public host name of this server, without https://, e.g. abc.ngrok-free.app
    public_host: str = field(default_factory=lambda: os.getenv("PUBLIC_HOST") or os.getenv("RENDER_EXTERNAL_HOSTNAME")
                             or os.getenv("NGROK_URL", ""))
    port: int = field(default_factory=lambda: int(os.getenv("PORT", "8080")))

    google_api_key: str = field(default_factory=lambda: os.getenv("GOOGLE_API_KEY", ""))
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    # Used when the main model is overloaded, so a caller never hits a dead line.
    gemini_fallbacks: list = field(default_factory=lambda: [m.strip() for m in os.getenv(
        "GEMINI_FALLBACK_MODELS", "gemini-flash-lite-latest,gemini-flash-latest").split(",") if m.strip()])

    twilio_account_sid: str = field(default_factory=lambda: os.getenv("TWILIO_ACCOUNT_SID", ""))
    twilio_auth_token: str = field(default_factory=lambda: os.getenv("TWILIO_AUTH_TOKEN", ""))
    twilio_phone_number: str = field(default_factory=lambda: os.getenv("TWILIO_PHONE_NUMBER", ""))
    validate_signature: bool = field(default_factory=lambda: _flag("VALIDATE_TWILIO_SIGNATURE", True))

    owner_phone: str = field(default_factory=lambda: os.getenv("OWNER_PHONE", ""))
    send_sms: bool = field(default_factory=lambda: _flag("SEND_SMS", True))

    reminders: bool = field(default_factory=lambda: _flag("REMINDERS", True))
    reminder_hour: int = field(default_factory=lambda: int(os.getenv("REMINDER_HOUR", "18")))

    # Public "Talk to Swagat" browser demo.
    browser_calls: bool = field(default_factory=lambda: _flag("BROWSER_CALLS", True))
    browser_calls_per_day: int = field(default_factory=lambda: int(os.getenv("BROWSER_CALLS_PER_DAY", "60")))
    browser_calls_per_ip_hour: int = field(default_factory=lambda: int(os.getenv("BROWSER_CALLS_PER_IP_HOUR", "6")))
    browser_call_max_seconds: int = field(default_factory=lambda: int(os.getenv("BROWSER_CALL_MAX_SECONDS", "300")))
    browser_calls_per_visitor: int = field(default_factory=lambda: int(os.getenv("BROWSER_CALLS_PER_VISITOR", "4")))

    # Cost and abuse limits. Twilio credit has to last until judging ends.
    phone_call_max_seconds: int = field(default_factory=lambda: int(os.getenv("PHONE_CALL_MAX_SECONDS", "600")))
    max_live_calls: int = field(default_factory=lambda: int(os.getenv("MAX_LIVE_CALLS", "8")))
    outbound_calls_per_day: int = field(default_factory=lambda: int(os.getenv("OUTBOUND_CALLS_PER_DAY", "60")))
    outbound_calls_per_number: int = field(default_factory=lambda: int(os.getenv("OUTBOUND_CALLS_PER_NUMBER", "8")))
    sms_per_day: int = field(default_factory=lambda: int(os.getenv("SMS_PER_DAY", "150")))
    sms_per_number: int = field(default_factory=lambda: int(os.getenv("SMS_PER_NUMBER", "15")))
    # Check Twilio's signature on the WebSocket handshake as well as on webhooks.
    validate_ws_signature: bool = field(default_factory=lambda: _flag("VALIDATE_WS_SIGNATURE", True))
    # If the caller says nothing for this long after Swagat finishes speaking, check they're still there.
    silence_seconds: float = field(default_factory=lambda: float(os.getenv("SILENCE_SECONDS", "15")))
    # Shown on the public page so visitors can also phone in.
    public_phone_display: str = field(default_factory=lambda: os.getenv("PUBLIC_PHONE_DISPLAY", ""))

    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", "swagat.db"))
    dashboard_token: str = field(default_factory=lambda: os.getenv("DASHBOARD_TOKEN", ""))

    # Optional Google Sheets mirror of bookings and messages.
    google_sheet_id: str = field(default_factory=lambda: os.getenv("GOOGLE_SHEET_ID", ""))
    google_service_account_file: str = field(default_factory=lambda: os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", ""))

    # Voices: Google's Chirp 3 HD "Kore", a natural female voice, in Indian English and Hindi, so the
    # receptionist sounds like the same person in both languages. Any Twilio-supported voice works,
    # e.g. TTS_PROVIDER=ElevenLabs with ElevenLabs voice IDs.
    english_voice: str = field(default_factory=lambda: os.getenv("ENGLISH_VOICE", "en-IN-Chirp3-HD-Kore"))
    hindi_voice: str = field(default_factory=lambda: os.getenv("HINDI_VOICE", "hi-IN-Chirp3-HD-Kore"))
    tts_provider: str = field(default_factory=lambda: os.getenv("TTS_PROVIDER", "Google"))
    # Speech recognition: Twilio recommends Deepgram nova-3 for en-IN and hi-IN.
    transcription_provider: str = field(default_factory=lambda: os.getenv("TRANSCRIPTION_PROVIDER", "Deepgram"))
    speech_model: str = field(default_factory=lambda: os.getenv("SPEECH_MODEL", "nova-3-general"))
    # "multi" lets Deepgram nova-3 understand Hindi, English and Hinglish in the same sentence,
    # so a caller can switch language at any moment. Set it empty to listen in one language at a time.
    transcription_language: str = field(default_factory=lambda: os.getenv("TRANSCRIPTION_LANGUAGE", "multi"))

    @property
    def ws_url(self) -> str:
        return f"wss://{self.public_host}/ws"
