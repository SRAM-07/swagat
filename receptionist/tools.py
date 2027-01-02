"""The actions the receptionist can take during a call, and their declarations for Gemini.

Every tool returns a small dict that Gemini turns into a spoken reply. Tools never trust the model
for anything that matters: slots are re-checked on booking, and callers can only change bookings
made from their own phone number.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .config import Business, Settings
from .guard import can_ring
from .notify import Notifier
from .scheduling import check_slot, free_slots, is_free, next_open_days, now_local, opening_window
from .store import Store

log = logging.getLogger("swagat.tools")

MAX_UPCOMING_PER_CALLER = 5   # one caller can't fill the whole calendar


@dataclass
class CallContext:
    call_sid: str
    caller: str
    biz: Business
    settings: Settings
    store: Store
    notifier: Notifier
    waitlister: object | None = None    # receptionist.waitlist.Waitlister
    offer: dict | None = None           # set on outbound waitlist calls (see Waitlister.describe_offer)
    reminder: dict | None = None        # the booking, on outbound reminder calls
    language: str = "english"           # english | hindi
    # On live calls, bookings, cancellations and moves need a read-back and a "yes" in a later turn.
    confirm_required: bool = False
    turn: int = 0                       # caller turns so far (the agent counts them)
    proposed: dict = field(default_factory=dict)   # action key -> turn it was read back in
    owner_notes: list = field(default_factory=list)  # live hints the owner whispered from the dashboard
    # Actions for the WebSocket loop to carry out after the reply is spoken.
    pending: list[dict] = field(default_factory=list)
    outcome: str | None = None
    # A finished sentence for the caller in each language, so Gemini needn't phrase it.
    say: dict = field(default_factory=dict)
    settled: bool = False               # we called them, and got the answer we called for


# --- helpers ----------------------------------------------------------------

def clean_name(value: str) -> str:
    """Names end up in texts, greetings and later prompts: keep letters only (any script), and keep it short."""
    kept = "".join(c if unicodedata.category(c)[0] in "LM" or c in " .'-" else " " for c in str(value))
    return re.sub(r"\s+", " ", kept).strip(" .'-")[:40].strip().title()


PLACEHOLDERS = {"guest", "customer", "caller", "unknown", "sir", "madam", "name", "user", "anonymous"}


def _parse_date(value: str, today: date) -> date:
    v = value.strip().lower()
    if v in {"today", "aaj"}:
        return today
    if v in {"tomorrow", "kal"}:
        return today + timedelta(days=1)
    return date.fromisoformat(v)


def _parse_time(value: str) -> time:
    v = value.strip().upper().replace(".", ":")
    for fmt in ("%H:%M", "%I:%M %p", "%I %p", "%I:%M%p", "%I%p"):
        try:
            return datetime.strptime(v, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"could not read the time {value!r}")


def _say_time(t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0").replace(":00", "")


def _say_day(d: date, today: date) -> str:
    if d == today:
        return "today"
    if d == today + timedelta(days=1):
        return "tomorrow"
    return d.strftime("%A, %d %B").replace(" 0", " ")


def _public(b: dict, today: date) -> dict:
    start = datetime.fromisoformat(b["start"])
    return {
        "reference": b["ref"],
        "name": b["customer_name"],
        "service": b["service"],
        "when": f"{_say_day(start.date(), today)} at {_say_time(start)}",
        "date": start.date().isoformat(),
        "time": start.strftime("%H:%M"),
    }


def _confirmed(ctx: CallContext, key: tuple, read_back: str, english: str = "", hindi: str = "") -> dict | None:
    """Return None if the caller already agreed to exactly this action; otherwise ask for a yes.

    The first call for an action only records it and tells the model to read it back. The action
    runs when the model calls again with the same details in a later turn, after the caller replied.
    """
    if not ctx.confirm_required:
        return None
    asked = ctx.proposed.get(key)
    if asked is not None and asked < ctx.turn:
        ctx.proposed.pop(key, None)
        return None
    ctx.proposed = {key: ctx.turn}  # only the latest proposal counts
    ctx.say = {"english": english, "hindi": hindi}
    return {"done": False, "needs_confirmation": True,
            "instruction": f"Not done yet. Read this back and ask the caller to confirm: {read_back}. "
                           "Call again with the same details only after they say yes; if they change anything, use the new details."}


def _texts(ctx: CallContext, number: str) -> bool:
    """Whether this person really gets an SMS, so Swagat never promises one that isn't coming."""
    return number.startswith("+") and not getattr(ctx.notifier, "quiet", False)


def _owns(ctx: CallContext, b: dict | None) -> bool:
    return bool(b) and b["status"] == "booked" and b["phone"] == ctx.caller


# --- tools --------------------------------------------------------------------

def check_availability(ctx: CallContext, service: str, date: str, preferred_time: str | None = None) -> dict:
    biz = ctx.biz
    now = now_local(biz)
    svc = biz.find_service(service)
    if not svc:
        return {"error": "unknown service", "services": [s.name for s in biz.services]}
    try:
        day = _parse_date(date, now.date())
    except ValueError:
        return {"error": "date must be YYYY-MM-DD"}

    if preferred_time:
        try:
            start = datetime.combine(day, _parse_time(preferred_time))
        except ValueError as e:
            return {"error": str(e)}
        reason = check_slot(biz, ctx.store, start, svc.minutes, now)
        if reason is None:
            return {"service": svc.name, "available": True, "date": day.isoformat(),
                    "time": start.strftime("%H:%M"), "say": f"{_say_day(day, now.date())} at {_say_time(start)} is free"}
        nearby = free_slots(biz, ctx.store, day, svc.minutes, now, after=start - timedelta(hours=2), limit=3)
    else:
        reason, nearby = None, free_slots(biz, ctx.store, day, svc.minutes, now)
        if not opening_window(biz, day):
            reason = f"we are closed on {day:%A}"
        elif day < now.date():
            reason = "that date has passed"
        elif day == now.date() and not nearby and now + timedelta(minutes=svc.minutes) > opening_window(biz, day)[1]:
            reason = "it is too late for today, we are closed or about to close (not fully booked)"
        elif day > now.date() + timedelta(days=biz.booking_window_days):
            reason = f"we only take bookings up to {biz.booking_window_days} days ahead"

    result: dict = {"service": svc.name, "minutes": svc.minutes, "price_rupees": svc.price, "date": day.isoformat()}
    if reason:
        result.update(available=False, reason=reason)
    if nearby:
        result["free_times"] = [_say_time(t) for t in nearby]
        result["say"] = ", ".join(_say_time(t) for t in nearby)
        result["note"] = "These are examples, not every free time. For any other time, call check_availability with preferred_time."
        return result
    # Nothing that day: offer the next days that have room.
    alternatives = []
    for d in next_open_days(biz, day + timedelta(days=1)):
        slots = free_slots(biz, ctx.store, d, svc.minutes, now, limit=3)
        if slots:
            alternatives.append({"date": d.isoformat(), "day": _say_day(d, now.date()),
                                 "free_times": [_say_time(t) for t in slots]})
    result.update(available=False, reason=result.get("reason") or "no free slots that day",
                  other_days=alternatives)
    return result


def book_appointment(ctx: CallContext, customer_name: str, service: str, date: str, time: str) -> dict:
    biz = ctx.biz
    now = now_local(biz)
    svc = biz.find_service(service)
    if not svc:
        return {"error": "unknown service", "services": [s.name for s in biz.services]}
    try:
        start = datetime.combine(_parse_date(date, now.date()), _parse_time(time))
    except ValueError as e:
        return {"error": str(e)}
    reason = check_slot(biz, ctx.store, start, svc.minutes, now)
    if reason:
        return {"booked": False, "reason": reason}
    name = clean_name(customer_name)
    if name.lower() in PLACEHOLDERS:
        name = ctx.store.last_name_for_phone(ctx.caller) or ""
    if not name:
        return {"booked": False, "reason": "ask the caller for their name first"}
    if len(ctx.store.upcoming_for_phone(ctx.caller, now)) >= MAX_UPCOMING_PER_CALLER:
        return {"booked": False, "reason": f"this number already has {MAX_UPCOMING_PER_CALLER} upcoming bookings; "
                                           "offer to change one of them or take a message"}
    ask = _confirmed(ctx, ("book", name.lower(), svc.name, start.isoformat()),
                     f"{svc.name} {_say_day(start.date(), now.date())} at {_say_time(start)} for {name}",
                     f"So that's a {spoken_service(svc.name)} {_say_day(start.date(), now.date())} at {_say_time(start)} for {name}. Shall I go ahead?",
                     f"{name} जी के लिए {hindi_when(start, now.date())} {spoken_service(svc.name)}। बुक कर दूँ?")
    if ask:
        return ask
    booking = ctx.store.create_booking(
        customer_name=name, phone=ctx.caller, service=svc.name, start=start,
        minutes=svc.minutes, language=ctx.language, call_sid=ctx.call_sid,
        is_free=lambda: is_free(biz, ctx.store, start, svc.minutes),
    )
    if not booking:
        return {"booked": False, "reason": "someone just took that slot"}

    pub = _public(booking, now.date())
    ctx.outcome = "booked"
    when = start.strftime("%a %d %b, %I:%M %p")
    ctx.notifier.sms(ctx.caller, f"{biz.name}: {svc.name} booked for {booking['customer_name']} on {when}. "
                                 f"Ref {booking['ref']}. {biz.address}. Reply not monitored; call us to change.")
    ctx.notifier.sms_owner(f"New booking {booking['ref']}: {booking['customer_name']} ({ctx.caller}), {svc.name}, {when}")
    ctx.notifier.booking_changed("booked", booking)
    texted = _texts(ctx, ctx.caller)
    ctx.say = {
        "english": f"Done! You're booked for {pub['when']}. Your reference is {spoken_ref(booking['ref'])}."
                   + (" I'm sending you a text too." if texted else "") + " Anything else?",
        "hindi": f"हो गया! {hindi_when(start, now.date())} की booking पक्की है। Reference number {spoken_ref(booking['ref'])} है।"
                 + (" SMS भी भेज रही हूँ।" if texted else "") + " और कुछ?"}
    return {"booked": True, **pub, "price_rupees": svc.price, "sms_sent_to_caller": _texts(ctx, ctx.caller)}


def find_my_bookings(ctx: CallContext) -> dict:
    now = now_local(ctx.biz)
    rows = ctx.store.upcoming_for_phone(ctx.caller, now)
    return {"bookings": [_public(b, now.date()) for b in rows]}


def cancel_appointment(ctx: CallContext, reference: str) -> dict:
    now = now_local(ctx.biz)
    b = ctx.store.get_booking(reference.strip())
    if not _owns(ctx, b):
        return {"cancelled": False, "reason": "no active booking with that reference for this phone number",
                "bookings_for_this_number": [_public(x, now.date()) for x in ctx.store.upcoming_for_phone(ctx.caller, now)]}
    start = datetime.fromisoformat(b["start"])
    ask = _confirmed(ctx, ("cancel", b["ref"]),
                     f"cancel the {b['service']} {_say_day(start.date(), now.date())} at {_say_time(start)}",
                     f"That's your {spoken_service(b['service'])} {_say_day(start.date(), now.date())} at {_say_time(start)}. Shall I cancel it?",
                     f"{hindi_when(start, now.date())} का {spoken_service(b['service'])}। इसे cancel कर दूँ?")
    if ask:
        return ask
    ctx.store.cancel_booking(b["ref"])
    ctx.outcome = "cancelled"
    if ctx.reminder and ctx.reminder["ref"] == b["ref"]:
        ctx.store.set_reminder(b["ref"], "cancelled")
    if ctx.waitlister:
        ctx.waitlister.slot_freed(datetime.fromisoformat(b["start"]), b["minutes"])
    ctx.notifier.sms(ctx.caller, f"{ctx.biz.name}: your {b['service']} booking (ref {b['ref']}) is cancelled.")
    ctx.notifier.sms_owner(f"Cancelled {b['ref']}: {b['customer_name']}, {b['service']}, {b['start']}")
    ctx.notifier.booking_changed("cancelled", b)
    ctx.say = {"english": "Okay, that's cancelled. Would you like another time instead?",
               "hindi": "ठीक है, cancel हो गया। क्या कोई और समय चाहिए?"}
    if ctx.reminder:  # they chose to cancel rather than move it, so don't ask again
        ctx.say = {"english": "Okay, that's cancelled. Thank you for telling us!",
                   "hindi": "ठीक है, cancel हो गया। बताने के लिए धन्यवाद!"}
        ctx.settled = True
    return {"cancelled": True, **_public(b, now.date())}


def reschedule_appointment(ctx: CallContext, reference: str, new_date: str, new_time: str) -> dict:
    now = now_local(ctx.biz)
    old = ctx.store.get_booking(reference.strip())
    if not _owns(ctx, old):
        return {"rescheduled": False, "reason": "no active booking with that reference for this phone number"}
    try:
        new_start = datetime.combine(_parse_date(new_date, now.date()), _parse_time(new_time))
    except ValueError as e:
        return {"error": str(e)}
    ask = _confirmed(ctx, ("move", old["ref"], new_start.isoformat()),
                     f"move the {old['service']} to {_say_day(new_start.date(), now.date())} at {_say_time(new_start)}",
                     f"I'll move your {spoken_service(old['service'])} to {_say_day(new_start.date(), now.date())} at {_say_time(new_start)}. Shall I go ahead?",
                     f"आपका {spoken_service(old['service'])} {hindi_when(new_start, now.date())} पर कर दूँ?")
    if ask:
        return ask
    # Free the old slot first so moving within an overlapping window works, and restore it on failure.
    # Hold the calendar throughout, so nobody can take the old slot before we know the move worked.
    with ctx.store.exclusive():
        ctx.store.cancel_booking(old["ref"])
        needs_yes, ctx.confirm_required = ctx.confirm_required, False  # the caller already agreed to the move
        result: dict = {}
        try:
            result = book_appointment(ctx, old["customer_name"], old["service"], new_date, new_time)
        finally:
            ctx.confirm_required = needs_yes
            if not result.get("booked"):
                with ctx.store._tx() as conn:  # put the original booking back
                    conn.execute("UPDATE bookings SET status='booked', cancelled_at=NULL WHERE ref=?", (old["ref"],))
    ctx.say = {}
    if not result.get("booked"):
        return {"rescheduled": False, "reason": result.get("reason") or result.get("error")}
    ctx.outcome = "rescheduled"
    if ctx.reminder and ctx.reminder["ref"] == old["ref"]:
        ctx.store.set_reminder(old["ref"], "rescheduled")
        ctx.store.set_reminder(result["reference"], "confirmed")
    ctx.notifier.booking_changed("cancelled (moved)", old)
    if ctx.waitlister:
        ctx.waitlister.slot_freed(datetime.fromisoformat(old["start"]), old["minutes"])
    ctx.say = {"english": f"Done, it's moved to {result['when']}. Your new reference is {spoken_ref(result['reference'])}. Anything else?",
               "hindi": f"हो गया! अब आपका समय {hindi_when(new_start, now.date())} है। नया reference number {spoken_ref(result['reference'])} है। और कुछ?"}
    return {"rescheduled": True, "old": _public(old, now.date()), "new": {k: v for k, v in result.items() if k != "booked"}}


def join_waitlist(ctx: CallContext, customer_name: str, service: str, date: str,
                  earliest_time: str | None = None, latest_time: str | None = None) -> dict:
    biz = ctx.biz
    now = now_local(biz)
    svc = biz.find_service(service)
    if not svc:
        return {"error": "unknown service", "services": [s.name for s in biz.services]}
    try:
        day = _parse_date(date, now.date())
        earliest = _parse_time(earliest_time).strftime("%H:%M") if earliest_time else None
        latest = _parse_time(latest_time).strftime("%H:%M") if latest_time else None
    except ValueError as e:
        return {"error": str(e)}
    if day < now.date() or not opening_window(biz, day):
        return {"joined": False, "reason": "we are not open that day"}
    if not can_ring(ctx.caller):
        return {"joined": False, "reason": "the caller's number is hidden, so we can't call them back; offer another time or day"}
    name = clean_name(customer_name)
    if not name or name.lower() in PLACEHOLDERS:
        known = ctx.store.last_name_for_phone(ctx.caller)
        if not known:
            return {"joined": False, "reason": "ask the caller for their name first"}
        name = known
    entry = ctx.store.add_waitlist(customer_name=name.title(), phone=ctx.caller, service=svc.name,
                                   minutes=svc.minutes, day=day.isoformat(), earliest=earliest, latest=latest,
                                   language=ctx.language)
    ctx.outcome = ctx.outcome or "waitlisted"
    window = "any time"
    if earliest or latest:
        window = f"between {earliest or 'opening'} and {latest or 'closing'}"
    return {"joined": True, "name": entry["customer_name"], "service": svc.name,
            "day": _say_day(day, now.date()), "window": window,
            "promise": ("we will ring them right here in the browser the moment a matching slot opens, "
                        "as long as they keep this page open" if ctx.caller.startswith("client:")
                        else "we will phone this number automatically the moment a matching slot opens")}


def accept_offer(ctx: CallContext) -> dict:
    if not (ctx.offer and ctx.waitlister):
        return {"error": "this is not a waitlist offer call"}
    if ctx.settled:   # a "thank you" after the yes must never try to book the same slot twice
        return {"booked": True, "already_done": "The slot is theirs and they know it. Just say a short goodbye and call end_call."}
    entry, start = ctx.offer["entry"], ctx.offer["start"]
    biz = ctx.biz
    booking = ctx.store.create_booking(
        customer_name=entry["customer_name"], phone=entry["phone"], service=entry["service"], start=start,
        minutes=entry["minutes"], language=ctx.language, call_sid=ctx.call_sid,
        is_free=lambda: is_free(biz, ctx.store, start, entry["minutes"]),
    )
    if not booking:
        ctx.waitlister.offer_finished(ctx.offer["id"], "taken")
        return {"booked": False, "reason": "sorry, someone else booked it a moment ago; they stay on the waitlist"}
    ctx.store.finish_offer(ctx.offer["id"], "accepted", booking_ref=booking["ref"])
    ctx.store.set_waitlist_status(entry["id"], "booked")
    ctx.outcome = "filled from waitlist"
    ctx.waitlister.on_event("accepted")
    now = now_local(biz)
    when = start.strftime("%a %d %b, %I:%M %p")
    ctx.notifier.sms(entry["phone"], f"{biz.name}: {entry['service']} booked for {booking['customer_name']} on {when}. "
                                     f"Ref {booking['ref']}. {biz.address}.")
    ctx.notifier.sms_owner(f"Waitlist filled a cancelled slot: {booking['customer_name']} ({entry['phone']}), "
                           f"{entry['service']}, {when}. Ref {booking['ref']}")
    ctx.notifier.booking_changed("booked (waitlist)", booking)
    ref = spoken_ref(booking["ref"])
    ctx.say = {
        "hindi": f"हो गया! आपका {entry['service']} {hindi_when(start, now.date())} के लिए बुक है। आपका reference number {ref} है। मिलते हैं!",
        "english": f"Done! Your {entry['service']} is booked for {_public(booking, now.date())["when"]}. Your reference is {ref}. See you then!"}
    ctx.settled = True
    return {"booked": True, **_public(booking, now.date()), "sms_sent_to_caller": _texts(ctx, entry["phone"])}


def decline_offer(ctx: CallContext, keep_on_waitlist: bool = True) -> dict:
    if not (ctx.offer and ctx.waitlister):
        return {"error": "this is not a waitlist offer call"}
    if ctx.settled:
        return {"error": "they already accepted and the slot is booked; if they changed their mind, use cancel_appointment"}
    if not keep_on_waitlist:
        ctx.store.set_waitlist_status(ctx.offer["entry"]["id"], "removed")
    ctx.waitlister.offer_finished(ctx.offer["id"], "declined")
    ctx.outcome = "declined offer"
    return {"declined": True, "still_on_waitlist": keep_on_waitlist}


def confirm_booking(ctx: CallContext) -> dict:
    if not ctx.reminder:
        return {"error": "this is not a reminder call"}
    ctx.store.set_reminder(ctx.reminder["ref"], "confirmed")
    ctx.outcome = "confirmed"
    return {"confirmed": True, **_public(ctx.reminder, now_local(ctx.biz).date())}


def take_message(ctx: CallContext, message: str, caller_name: str = "", urgent: bool = False) -> dict:
    if not clean_name(caller_name) or clean_name(caller_name).lower() in PLACEHOLDERS:
        caller_name = ctx.store.last_name_for_phone(ctx.caller) or ""
        if not caller_name and not urgent:
            return {"next_step": "Nothing went wrong. Just ask the caller for their name, then call take_message again with it."}
    m = ctx.store.add_message(caller_name=clean_name(caller_name) or "Caller", phone=ctx.caller, message=message.strip()[:500],
                              urgent=urgent, call_sid=ctx.call_sid)
    ctx.outcome = ctx.outcome or "message"
    flag = "URGENT " if urgent else ""
    ctx.notifier.sms_owner(f"{flag}Message from {m['caller_name']} ({ctx.caller}): {m['message']}")
    ctx.notifier.message_taken(m)
    return {"saved": True, "owner": ctx.biz.owner_name}


def transfer_to_human(ctx: CallContext, reason: str) -> dict:
    if not ctx.settings.owner_phone:
        return {"transferred": False, "reason": "no one is available to take calls; offer to take a message instead"}
    ctx.pending.append({"type": "transfer", "reason": reason})
    ctx.outcome = "transferred"
    return {"transferred": True, "say_first": f"a short line saying you are connecting them to {ctx.biz.owner_name}"}


def switch_language(ctx: CallContext, language: str) -> dict:
    lang = "hindi" if language.strip().lower().startswith(("hi", "हि")) else "english"
    if lang != ctx.language:
        ctx.language = lang
        ctx.pending.append({"type": "language", "language": lang})
    return {"language": lang}


def spoken_ref(ref: str) -> str:
    """Digit by digit, with small pauses."""
    return ", ".join(str(ref))


def spoken_service(name: str) -> str:
    """"Haircut (men)" is how a price list says it; "men's haircut" is how a person does."""
    m = re.fullmatch(r"(.+?)\s*\((men|women|kids)\)", name.strip(), re.I)
    text = f"{m[2]}{'' if m[2].lower() == 'kids' else chr(39) + 's'} {m[1].lower()}" if m else name.strip()
    return text if text.isupper() else text[:1].lower() + text[1:]


def hindi_when(start: datetime, today: date) -> str:
    """"कल शाम 6 बजे": how a time is said in Hindi."""
    days = (start.date() - today).days
    day = "आज" if days == 0 else "कल" if days == 1 else start.strftime("%d/%m")
    part = "सुबह" if start.hour < 12 else "दोपहर" if start.hour < 16 else "शाम"
    return f"{day} {part} {start.hour % 12 or 12}{f' बजकर {start.minute} मिनट' if start.minute else ' बजे'}"


def end_call(ctx: CallContext) -> dict:
    ctx.pending.append({"type": "hangup"})
    return {"ending": True}


TOOLS = {
    f.__name__: f
    for f in (check_availability, book_appointment, find_my_bookings, cancel_appointment,
              reschedule_appointment, join_waitlist, accept_offer, decline_offer, confirm_booking, take_message,
              transfer_to_human, switch_language, end_call)
}

_DATE = {"type": "string", "description": "Date as YYYY-MM-DD in the business time zone."}
_TIME = {"type": "string", "description": "24-hour time as HH:MM, e.g. 17:30."}

DECLARATIONS = [
    {
        "name": "check_availability",
        "description": "Find free appointment times for a service on a date. Use before offering or booking any time.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "description": "Service name from the list, e.g. 'Haircut (men)'."},
                "date": _DATE,
                "preferred_time": {**_TIME, "description": "Optional time the caller asked for, as HH:MM."},
            },
            "required": ["service", "date"],
        },
    },
    {
        "name": "book_appointment",
        "description": "Book a confirmed slot. Only call after the caller has agreed to the exact service, day and time and given their name.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string"},
                "service": {"type": "string"},
                "date": _DATE,
                "time": _TIME,
            },
            "required": ["customer_name", "service", "date", "time"],
        },
    },
    {
        "name": "find_my_bookings",
        "description": "List upcoming bookings made from the caller's phone number.",
        "parameters_json_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "cancel_appointment",
        "description": "Cancel one of the caller's bookings after they confirm which one.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"reference": {"type": "string", "description": "Four digit booking reference."}},
            "required": ["reference"],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": "Move one of the caller's bookings to a new free slot. Check availability first.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"reference": {"type": "string"}, "new_date": _DATE, "new_time": _TIME},
            "required": ["reference", "new_date", "new_time"],
        },
    },
    {
        "name": "join_waitlist",
        "description": "Put the caller on the waitlist when nothing suitable is free. Swagat will phone them automatically if a matching slot opens.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string"},
                "service": {"type": "string"},
                "date": _DATE,
                "earliest_time": {**_TIME, "description": "Optional earliest acceptable start, HH:MM."},
                "latest_time": {**_TIME, "description": "Optional latest acceptable start, HH:MM."},
            },
            "required": ["customer_name", "service", "date"],
        },
    },
    {
        "name": "accept_offer",
        "description": "On a waitlist offer call: book the offered slot once the person says yes.",
        "parameters_json_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "decline_offer",
        "description": "On a waitlist offer call: the person does not want the offered slot.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"keep_on_waitlist": {"type": "boolean", "description": "False if they no longer want to be called."}},
        },
    },
    {
        "name": "confirm_booking",
        "description": "On a reminder call: the customer says they are still coming.",
        "parameters_json_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "take_message",
        "description": "Leave a message for the owner, for questions you cannot answer, complaints or callbacks.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "caller_name": {"type": "string"},
                "message": {"type": "string", "description": "The message in plain English, with any details the owner needs."},
                "urgent": {"type": "boolean"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "transfer_to_human",
        "description": "Connect the caller to the owner. Only when they insist on a person or it is a complaint or emergency.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
    {
        "name": "switch_language",
        "description": "Switch the call's speech language. Call it as soon as the caller speaks or asks for Hindi (or switches back to English).",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"language": {"type": "string", "enum": ["english", "hindi"]}},
            "required": ["language"],
        },
    },
    {
        "name": "end_call",
        "description": "Hang up after you have said goodbye and the caller has nothing else.",
        "parameters_json_schema": {"type": "object", "properties": {}},
    },
]


def run_tool(ctx: CallContext, name: str, args: dict) -> dict:
    fn = TOOLS.get(name)
    if not fn:
        return {"error": f"unknown tool {name}"}
    try:
        result = fn(ctx, **(args or {}))
    except TypeError as e:
        result = {"error": f"bad arguments: {e}"}
    except Exception as e:  # noqa: BLE001 - a tool bug must not drop the call
        log.exception("tool %s failed", name)
        result = {"error": f"internal error: {type(e).__name__}"}
    log.info("tool %s(%s) -> %s", name, args, result)
    return result
