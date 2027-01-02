import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from google.genai import types

from receptionist.config import Settings, load_business
from receptionist.main import create_app
from receptionist.notify import Notifier
from receptionist.scheduling import free_slots, next_open_days, now_local
from receptionist.store import Store
from receptionist.tools import CallContext, run_tool

CALLER = "+919800000001"


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=str(tmp_path / "t.db"), public_host="example.test", validate_signature=False,
                    twilio_account_sid="", twilio_auth_token="", owner_phone="", send_sms=False)


@pytest.fixture
def ctx(settings):
    return CallContext(call_sid="CA1", caller=CALLER, biz=load_business(), settings=settings,
                       store=Store(settings.db_path), notifier=Notifier(settings))


def an_open_day(biz):
    """The next day that is open all evening: Sundays close at six."""
    from receptionist.scheduling import opening_window
    days = next_open_days(biz, now_local(biz).date() + timedelta(days=1))
    return next(d for d in days if opening_window(biz, d)[1].hour >= 20)


def test_free_slots_respect_capacity_and_hours(ctx):
    ctx.biz.capacity = 2
    day = an_open_day(ctx.biz)
    slots = free_slots(ctx.biz, ctx.store, day, 30, now_local(ctx.biz), limit=1000)
    assert slots and all(s.date() == day for s in slots)
    first = slots[0].strftime("%H:%M")
    # Capacity is 2: two bookings fill the slot, a third is refused.
    for name in ("Asha", "Bala"):
        r = run_tool(ctx, "book_appointment", {"customer_name": name, "service": "Haircut (men)",
                                               "date": day.isoformat(), "time": first})
        assert r["booked"], r
    r = run_tool(ctx, "book_appointment", {"customer_name": "Chitra", "service": "haircut men",
                                           "date": day.isoformat(), "time": first})
    assert not r["booked"] and "full" in r["reason"]


def test_closed_day_offers_other_days(ctx):
    ctx.biz.hours["monday"] = None  # pretend Monday is the weekly holiday
    today = now_local(ctx.biz).date()
    monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    r = run_tool(ctx, "check_availability", {"service": "Facial", "date": monday.isoformat()})
    assert r["available"] is False and "closed" in r["reason"]
    assert r["other_days"]


def test_callers_can_only_cancel_their_own_bookings(ctx, settings):
    day = an_open_day(ctx.biz)
    r = run_tool(ctx, "book_appointment", {"customer_name": "asha rao", "service": "Facial",
                                           "date": day.isoformat(), "time": "15:00"})
    assert r["booked"] and r["name"] == "Asha Rao"
    stranger = CallContext(call_sid="CA2", caller="+919800000002", biz=ctx.biz, settings=settings,
                           store=ctx.store, notifier=ctx.notifier)
    assert run_tool(stranger, "cancel_appointment", {"reference": r["reference"]})["cancelled"] is False
    assert run_tool(ctx, "cancel_appointment", {"reference": r["reference"]})["cancelled"] is True


def test_reschedule_restores_original_if_new_slot_is_bad(ctx):
    day = an_open_day(ctx.biz)
    r = run_tool(ctx, "book_appointment", {"customer_name": "Asha", "service": "Facial",
                                           "date": day.isoformat(), "time": "11:00"})
    bad = run_tool(ctx, "reschedule_appointment", {"reference": r["reference"], "new_date": day.isoformat(),
                                                   "new_time": "03:00"})
    assert bad["rescheduled"] is False
    assert ctx.store.get_booking(r["reference"])["status"] == "booked"
    good = run_tool(ctx, "reschedule_appointment", {"reference": r["reference"], "new_date": day.isoformat(),
                                                    "new_time": "16:00"})
    assert good["rescheduled"] is True
    assert ctx.store.get_booking(r["reference"])["status"] == "cancelled"


def test_transfer_without_owner_phone_falls_back_to_message(ctx):
    assert run_tool(ctx, "transfer_to_human", {"reason": "complaint"})["transferred"] is False
    assert run_tool(ctx, "take_message", {"caller_name": "Ravi", "message": "Call me back", "urgent": True})["saved"]
    assert ctx.store.recent_messages()[0]["urgent"] == 1


def said(ws):
    """Collect one streamed reply: text tokens until the one marked last."""
    out = []
    while True:
        m = json.loads(ws.receive_text())
        assert m["type"] == "text", m
        out.append(m["token"])
        if m["last"]:
            return "".join(out)


# --- end to end over the WebSocket, with a scripted stand-in for Gemini -----------------------

def model_turn(*parts):
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))])


def call(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


def text(t):
    return types.Part.from_text(text=t)


def test_full_call_books_in_hindi_and_hangs_up(settings, monkeypatch):
    biz = load_business()
    day = an_open_day(biz).isoformat()
    script = [
        model_turn(call("switch_language", language="hindi")),
        model_turn(text("ज़रूर, आपको कौन सी service चाहिए?")),
        model_turn(call("check_availability", service="Haircut (men)", date=day)),
        model_turn(text("पाँच बजे और छह बजे खाली है।")),
        model_turn(call("book_appointment", customer_name="Ravi", service="Haircut (men)", date=day, time="17:00")),
        model_turn(text("धन्यवाद!"), call("end_call")),
        model_turn(text("धन्यवाद!")),
    ]
    seen_configs = []

    async def fake_generate(contents, config):
        seen_configs.append(config)
        return script.pop(0)

    monkeypatch.setattr("receptionist.main.asyncio.sleep", _no_sleep)
    app = create_app(settings, generate=fake_generate)
    client = TestClient(app)

    twiml = client.post("/twiml", data={"From": CALLER, "CallSid": "CA9"}).text
    assert "ConversationRelay" in twiml and 'code="hi-IN"' in twiml and "wss://example.test/ws" in twiml
    assert 'transcriptionLanguage="multi"' in twiml and "Chirp3-HD" in twiml

    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CA9", "from": CALLER}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "मुझे haircut book करना है", "last": True}))
        assert json.loads(ws.receive_text()) == {"type": "language", "ttsLanguage": "hi-IN"}  # STT stays "multi"
        assert "service" in said(ws)
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "men's haircut, kal shaam", "last": True}))
        assert "पाँच" in said(ws)
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "पाँच बजे, नाम Ravi", "last": True}))
        assert "बुक कर दूँ" in said(ws)   # the read-back, said without asking Gemini again
        assert client.get("/api/state").json()["bookings"] == []   # nothing booked before the yes
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "हाँ", "last": True}))
        assert "SMS" in said(ws)
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "बस, धन्यवाद", "last": True}))
        assert said(ws) == "धन्यवाद, नमस्ते!"
        end = json.loads(ws.receive_text())
        assert end["type"] == "end" and json.loads(end["handoffData"])["action"] == "hangup"

    state = client.get("/api/state").json()
    assert state["bookings"][0]["customer_name"] == "Ravi" and state["bookings"][0]["language"] == "hindi"
    assert state["calls"][0]["outcome"] == "booked" and len(state["calls"][0]["transcript"]) == 11
    assert state["calls"][0]["transcript"][0]["role"] == "agent"  # the greeting is logged too
    # The prompt tells Gemini about the language switch on the next turn.
    assert "currently in Hindi" in seen_configs[-1].system_instruction

    # A returning caller is greeted by name.
    assert "welcome back" in client.post("/twiml", data={"From": CALLER}).text
    assert "Dashboard" in client.get("/dashboard").text or "Swagat" in client.get("/dashboard").text


async def _no_sleep(_):
    return None


def test_bad_twilio_signature_is_rejected(settings):
    settings.validate_signature, settings.twilio_auth_token = True, "secret"

    async def never(contents, config):
        raise AssertionError("not called")

    client = TestClient(create_app(settings, generate=never))
    assert client.post("/twiml", data={"From": CALLER}, headers={"X-Twilio-Signature": "nope"}).status_code == 403

    from twilio.request_validator import RequestValidator

    sig = RequestValidator("secret").compute_signature("https://example.test/twiml", {"From": CALLER})
    assert client.post("/twiml", data={"From": CALLER}, headers={"X-Twilio-Signature": sig}).status_code == 200


def test_outbound_call_treats_dialled_number_as_caller(settings, monkeypatch):
    async def fake_generate(contents, config):
        return model_turn(text("Hello!"))

    client = TestClient(create_app(settings, generate=fake_generate))
    # A booking under the dialled number, so the greeting proves we used `To`, not `From`.
    store = client.app.state.store
    biz = client.app.state.biz
    day = an_open_day(biz)
    store.create_booking(customer_name="Meera", phone=CALLER, service="Facial",
                         start=datetime.combine(day, datetime.min.time()).replace(hour=11), minutes=60,
                         language="english", call_sid="x", is_free=lambda: True)
    twiml = client.post("/twiml", data={"Direction": "outbound-api", "From": "+17312510297", "To": CALLER}).text
    assert "welcome back" in twiml and "Meera" in twiml

    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAout", "from": "+17312510297", "to": CALLER,
                                 "direction": "outbound-api"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hi", "last": True}))
        assert said(ws) == "Hello!"
    assert client.get("/api/state").json()["calls"][0]["phone"] == CALLER


def test_call_me_checks_token_and_number(settings):
    settings.dashboard_token = "tok"

    async def never(contents, config):
        raise AssertionError

    client = TestClient(create_app(settings, generate=never))
    assert client.post("/api/call-me", json={"to": CALLER}).status_code == 401
    assert client.post("/api/call-me?token=tok", json={"to": "98000"}).status_code == 400
    # Valid request, but Twilio is not configured in tests.
    assert client.post("/api/call-me?token=tok", json={"to": CALLER}).status_code == 503


# --- waitlist auto-fill ------------------------------------------------------------------------

def waitlist_app(settings, script):
    dialled = []

    async def fake_generate(contents, config):
        return script.pop(0)

    def fake_dialer(to, offer_id):
        dialled.append((to, offer_id))
        return f"CAoffer{offer_id}"

    app = create_app(settings, generate=fake_generate, dialer=fake_dialer)
    app.state.waitlister.run_inline = True
    return TestClient(app), dialled


def test_cancellation_calls_waitlist_and_fills_the_slot(settings, monkeypatch):
    monkeypatch.setattr("receptionist.main.asyncio.sleep", _no_sleep)
    biz = load_business()
    day = an_open_day(biz).isoformat()
    PRIYA, ANU = "+919800000005", "+919800000006"
    script = [
        # Ravi books the only chair at 18:00
        model_turn(call("book_appointment", customer_name="Ravi", service="Haircut (men)", date=day, time="18:00")),
        # Priya wants 18:00, it is full, she joins the waitlist (evening only)
        model_turn(call("join_waitlist", customer_name="Priya", service="Haircut (men)", date=day,
                        earliest_time="17:00", latest_time="20:00")),
        model_turn(text("You're on the waitlist.")),
        # Anu joins too, but only for the morning, so she must not be called for 18:00
        model_turn(call("join_waitlist", customer_name="Anu", service="Haircut (men)", date=day, latest_time="12:00")),
        model_turn(text("You're on the waitlist.")),
        # Swagat calls Priya; she says yes
        model_turn(call("accept_offer")),
        model_turn(text("Done, see you at six!")),
    ]
    client, dialled = waitlist_app(settings, script)

    def talk(caller, sid, words, extra=None):
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"type": "setup", "callSid": sid, "from": caller, **(extra or {})}))
            reply = None
            for w in ([words] if isinstance(words, str) else words):
                ws.send_text(json.dumps({"type": "prompt", "voicePrompt": w, "last": True}))
                reply = said(ws)
            return reply

    assert talk(CALLER, "CA1", ["book 6pm", "yes"]) .startswith("Done! You're booked for ")
    talk(PRIYA, "CA2", "6pm please, else waitlist")
    talk(ANU, "CA3", "morning waitlist")
    assert dialled == []

    ref = client.get("/api/state").json()["bookings"][0]["ref"]
    assert client.post(f"/api/bookings/{ref}/cancel").json() == {"cancelled": ref}
    assert len(dialled) == 1 and dialled[0][0] == PRIYA
    offer_id = dialled[0][1]

    twiml = client.post(f"/twiml?offer={offer_id}", data={"Direction": "outbound-api", "From": "+17312510297", "To": PRIYA}).text
    assert "Hi Priya" in twiml and "waitlist" in twiml and f'name="offer" value="{offer_id}"' in twiml

    reply = talk(PRIYA, "CAoffer", "yes!", {"to": PRIYA, "from": "+17312510297", "direction": "outbound-api",
                                             "customParameters": {"offer": str(offer_id)}})
    assert reply.startswith("Done! Your Haircut (men) is booked for ") and "6 PM" in reply   # said without asking Gemini
    state = client.get("/api/state").json()
    live = [b for b in state["bookings"] if b["status"] == "booked"]
    assert len(live) == 1 and live[0]["customer_name"] == "Priya" and live[0]["start"].endswith("18:00:00")
    assert state["offers"][0]["status"] == "accepted"
    assert len(dialled) == 1  # nobody else was called


def test_declines_and_missed_calls_move_down_the_list(settings):
    biz = load_business()
    day = an_open_day(biz).isoformat()
    client, dialled = waitlist_app(settings, [])
    store, wl = client.app.state.store, client.app.state.waitlister
    for i, name in enumerate(["A", "B", "C", "D"]):
        store.add_waitlist(customer_name=name, phone=f"+91980000010{i}", service="Facial", minutes=60, day=day,
                           earliest=None, latest=None, language="english")
    start = datetime.fromisoformat(f"{day}T15:00")
    wl.slot_freed(start, 60)
    assert [d[0][-1] for d in dialled] == ["0"]
    # A doesn't pick up: Twilio's status callback moves on to B
    client.post(f"/offer-status?offer={dialled[0][1]}", data={"CallStatus": "no-answer"})
    assert [d[0][-1] for d in dialled] == ["0", "1"]
    # Answering machine for B: hang up and move on to C
    assert "<Hangup/>" in client.post(f"/twiml?offer={dialled[1][1]}", data={"AnsweredBy": "machine_start"}).text
    assert [d[0][-1] for d in dialled] == ["0", "1", "2"]
    # C declines: we stop after three people for one slot
    wl.offer_finished(dialled[2][1], "declined")
    assert len(dialled) == 3
    # A late duplicate callback changes nothing
    client.post(f"/offer-status?offer={dialled[0][1]}", data={"CallStatus": "completed"})
    assert len(dialled) == 3


def test_waitlist_needs_a_real_name(ctx):
    day = an_open_day(ctx.biz).isoformat()
    r = run_tool(ctx, "join_waitlist", {"customer_name": "Guest", "service": "Facial", "date": day})
    assert r["joined"] is False and "name" in r["reason"]
    assert run_tool(ctx, "join_waitlist", {"customer_name": "asha", "service": "Facial", "date": day})["name"] == "Asha"


# --- reminder calls ----------------------------------------------------------------------------

def test_reminder_call_cancels_and_hands_the_slot_to_the_waitlist(settings, monkeypatch):
    monkeypatch.setattr("receptionist.main.asyncio.sleep", _no_sleep)
    biz = load_business()
    day = an_open_day(biz)
    script = [
        model_turn(text("Would you like to move it to another time, or cancel it?")),
        model_turn(call("cancel_appointment", reference="REF")),
    ]

    async def fake_generate(contents, config):
        turn = script.pop(0)
        for p in turn.candidates[0].content.parts:   # fill in the real booking reference
            if p.function_call and p.function_call.args.get("reference") == "REF":
                p.function_call.args["reference"] = ref
        return turn

    reminder_calls, offer_calls = [], []
    app = create_app(settings, generate=fake_generate, background=False,
                     dialer=lambda to, oid: offer_calls.append(to) or "CAo",
                     reminder_dialer=lambda to, r: reminder_calls.append((to, r)) or "CAr")
    app.state.waitlister.run_inline = app.state.reminders.run_inline = True
    client, store = TestClient(app), app.state.store
    start = datetime.combine(day, datetime.min.time()).replace(hour=18)
    ref = store.create_booking(customer_name="Ravi", phone=CALLER, service="Haircut (men)", start=start, minutes=30,
                               language="hindi", call_sid="x", is_free=lambda: True)["ref"]
    store.add_waitlist(customer_name="Priya", phone="+919800000005", service="Haircut (men)", minutes=30,
                       day=day.isoformat(), earliest=None, latest=None, language="english")

    assert client.post(f"/api/bookings/{ref}/remind").json() == {"reminding": ref}
    assert reminder_calls == [(CALLER, ref)]
    twiml = client.post(f"/twiml?reminder={ref}", data={"Direction": "outbound-api", "To": CALLER}).text
    assert "Ravi" in twiml and 'language="hi-IN"' in twiml and f'name="reminder" value="{ref}"' in twiml

    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CArem", "from": "+17312510297", "to": CALLER,
                                 "direction": "outbound-api", "customParameters": {"reminder": ref}}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "मैं नहीं आ पाऊँगा", "last": True}))
        assert "move" in said(ws)
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "cancel", "last": True}))
        assert "cancel कर दूँ?" in said(ws)
        assert store.get_booking(ref)["status"] == "booked"      # not before the yes
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "haan", "last": True}))
        assert "cancel हो गया" in said(ws)
    b = store.get_booking(ref)
    assert b["status"] == "cancelled" and b["reminder_status"] == "cancelled"
    assert offer_calls == ["+919800000005"]   # the freed slot went straight to the waitlist


def test_run_due_reminds_tomorrow_once_and_falls_back_to_sms(settings):
    app = create_app(settings, generate=None or (lambda c, k: None), background=False,
                     reminder_dialer=lambda to, r: "CAr")
    app.state.reminders.run_inline = True
    store, rem = app.state.store, app.state.reminders
    tomorrow = (now_local(app.state.biz) + timedelta(days=1)).date()
    if not app.state.biz.hours[["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][tomorrow.weekday()]]:
        return
    start = datetime.combine(tomorrow, datetime.min.time()).replace(hour=12)
    ref = store.create_booking(customer_name="Asha", phone=CALLER, service="Facial", start=start, minutes=60,
                               language="english", call_sid="x", is_free=lambda: True)["ref"]
    assert rem.run_due() == 1 and rem.run_due() == 0      # only once
    rem.finished(ref, "no_answer")
    assert store.get_booking(ref)["reminder_status"] == "no_answer"
    rem.finished(ref, "no_decision")                       # late callbacks change nothing
    assert store.get_booking(ref)["reminder_status"] == "no_answer"


def test_replies_stream_in_pieces_and_history_stays_tidy(settings):
    async def streaming(contents, config):
        async def gen():
            for piece in ["We have ", "five PM ", "and six PM free."]:
                yield model_turn(text(piece))
        return gen()

    client = TestClient(create_app(settings, generate=streaming, background=False))
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAs", "from": CALLER}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "any slots?", "last": True}))
        tokens = []
        while True:
            m = json.loads(ws.receive_text())
            tokens.append(m["token"])
            if m["last"]:
                break
    assert tokens == ["We have ", "five PM ", "and six PM free.", ""]
    transcript = client.get("/api/state").json()["calls"][0]["transcript"]
    assert transcript[-1]["text"] == "We have five PM and six PM free."


def test_merge_text_joins_streamed_pieces():
    from receptionist.agent import _merge_text
    parts = [text("Hi "), text("there"), call("end_call"), text("!")]
    merged = _merge_text(parts)
    assert [p.text for p in merged if p.text] == ["Hi there", "!"] and merged[1].function_call.name == "end_call"


def test_bookings_need_a_yes_in_a_later_turn(ctx):
    ctx.confirm_required = True
    day = an_open_day(ctx.biz).isoformat()
    args = {"customer_name": "Sriram", "service": "Facial", "date": day, "time": "15:00"}
    ctx.turn = 1
    assert run_tool(ctx, "book_appointment", args)["needs_confirmation"]
    assert run_tool(ctx, "book_appointment", args)["needs_confirmation"]          # same turn: still no
    ctx.turn = 2
    assert run_tool(ctx, "book_appointment", {**args, "customer_name": "Siddharth"})["needs_confirmation"]  # changed
    ctx.turn = 3
    r = run_tool(ctx, "book_appointment", {**args, "customer_name": "Siddharth"})
    assert r["booked"] and r["name"] == "Siddharth"


# --- browser demo ------------------------------------------------------------------------------

def test_landing_page_and_browser_endpoints(settings, monkeypatch):
    async def hello(contents, config):
        return model_turn(text("Hello!"))

    app = create_app(settings, generate=hello, background=False)
    client = TestClient(app)
    page = client.get("/").text
    assert "Talk to Swagat" in page and "Glow Studio" in page and "const BROWSER_READY = false" in page
    assert client.get("/static/twilio-voice.min.js").status_code == 200
    # Not configured in tests: a clear 503, not a crash.
    assert client.post("/api/browser-token").status_code == 503
    assert client.get("/api/session/not-valid").status_code == 404

    # A browser call: same relay path, demo greeting, and only that visitor's data is shown.
    twiml = client.post("/twiml?browser=1", data={"From": "client:web-0a1b2c3d"}).text
    assert "demo salon" in twiml
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAweb", "from": "client:web-0a1b2c3d"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hi", "last": True}))
        assert said(ws) == "Hello!"
    session = client.get("/api/session/web-0a1b2c3d").json()
    assert session["calls"][0]["transcript"][-1]["text"] == "Hello!"
    assert client.get("/api/session/web-ffffffff").json()["calls"] == []


def test_browser_tokens_are_rate_limited_and_scoped(settings):
    from receptionist.browser import BrowserCalls

    settings.twilio_account_sid, settings.twilio_auth_token = "AC" + "0" * 32, "token"
    settings.browser_calls_per_ip_hour, settings.browser_calls_per_day = 2, 3
    b = BrowserCalls(settings)
    assert b.allow("1.1.1.1") is None and b.allow("1.1.1.1") is None
    assert "wait" in b.allow("1.1.1.1")
    assert b.allow("2.2.2.2") is None
    assert "tomorrow" in b.allow("3.3.3.3")

    b._app_sid, b._key = "AP" + "1" * 32, ("SK" + "2" * 32, "secret")  # skip the Twilio setup calls
    import jwt
    claims = jwt.decode(b.token()["token"], "secret", algorithms=["HS256"])
    voice = claims["grants"]["voice"]
    assert voice["outgoing"]["application_sid"] == b._app_sid and voice["incoming"]["allow"]  # so the waitlist can ring them back


# --- create your own receptionist ----------------------------------------------------------------

def test_profiles_are_cleaned_and_bounded():
    from receptionist.builder import clean_profile
    p = clean_profile({"name": "  Smile   Dental ", "type": "dental clinic", "capacity": 99,
                       "hours": {"monday": "9-18", "tuesday": "09:00 – 18:00", "sunday": "closed", "friday": "25-99"},
                       "services": [{"name": "Cleaning", "minutes": 33, "price": 800}, {"name": "cleaning", "minutes": 10, "price": 1},
                                    {"name": "Root canal", "minutes": 900, "price": -5}]})
    assert p["name"] == "Smile Dental" and p["capacity"] == 10
    assert p["hours"]["monday"] == "09:00-18:00" and p["hours"]["tuesday"] == "09:00-18:00"
    assert p["hours"]["sunday"] == "closed" and p["hours"]["friday"] == "closed"
    assert [s["name"] for s in p["services"]] == ["Cleaning", "Root canal"]
    assert p["services"][0]["minutes"] == 35 and p["services"][1]["minutes"] == 240 and p["services"][1]["price"] == 0
    assert clean_profile({"hours": {}})["hours"]["monday"] == "10:00-19:00"   # never always-closed


def test_visitor_made_receptionist_takes_calls_in_its_own_sandbox(settings):
    settings.owner_phone = "+919999999999"
    profile = {"name": "Smile Dental", "type": "dental clinic", "address": "Koramangala",
               "hours": {d: "09:00-18:00" for d in ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]},
               "services": [{"name": "Cleaning", "minutes": 30, "price": 800}]}

    async def make_profile(description):
        assert "dental" in description.lower()
        return profile

    day = an_open_day(load_business()).isoformat()
    configs = []
    script = [model_turn(call("book_appointment", customer_name="Asha", service="Cleaning", date=day, time="10:00")),
              model_turn(text("Booked!"))]

    async def fake_generate(contents, config):
        configs.append(config)
        return script.pop(0)

    app = create_app(settings, generate=fake_generate, background=False, make_profile=make_profile)
    client = TestClient(app)
    r = client.post("/api/businesses", json={"description": "Smile Dental in Koramangala, cleaning 800"})
    assert r.status_code == 200
    biz_id = r.json()["id"]
    assert client.post("/api/businesses", json={"description": "too short"}).status_code == 400

    twiml = client.post("/twiml?browser=1", data={"From": "client:web-00000001", "biz": biz_id}).text
    assert "Smile Dental" in twiml and f'name="biz" value="{biz_id}"' in twiml
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAbox", "from": "client:web-00000001",
                                 "customParameters": {"biz": biz_id}}))
        for words in ["cleaning tomorrow at 10, Asha", "yes"]:
            ws.send_text(json.dumps({"type": "prompt", "voicePrompt": words, "last": True}))
            reply = said(ws)
    assert reply.startswith("Done! You're booked for ")
    assert "Smile Dental" in configs[0].system_instruction and "Glow Studio" not in configs[0].system_instruction
    # The booking lives in the sandbox, not in the real salon's calendar.
    assert client.get("/api/state").json()["bookings"] == []
    session = client.get(f"/api/session/web-00000001?biz={biz_id}").json()
    assert session["bookings"][0]["service"] == "Cleaning"
    assert client.get("/api/session/web-00000001").json()["bookings"] == []


# --- owner controls during a live call -----------------------------------------------------------

def test_owner_can_whisper_and_take_over(settings, monkeypatch):
    monkeypatch.setattr("receptionist.main.asyncio.sleep", _no_sleep)
    settings.owner_phone = "+919999999999"
    configs = []

    async def fake_generate(contents, config):
        configs.append(config)
        return model_turn(text("Sure."))

    client = TestClient(create_app(settings, generate=fake_generate, background=False))
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAlive", "from": CALLER}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "how much is a facial?", "last": True}))
        said(ws)
        assert client.get("/api/state").json()["live"] == ["CAlive"]
        assert client.post("/api/calls/CAlive/whisper", json={"text": "offer 10% off today"}).json() == {"ok": True}
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "ok", "last": True}))
        said(ws)
        assert "offer 10% off today" in configs[-1].system_instruction
        assert client.post("/api/calls/CAlive/takeover").json() == {"ok": True}
        assert "connecting you" in said(ws)
        end = json.loads(ws.receive_text())
        assert end["type"] == "end" and json.loads(end["handoffData"])["action"] == "transfer"
    transcript = client.get("/api/state").json()["calls"][0]["transcript"]
    assert any(t["role"] == "owner" for t in transcript)
    assert client.post("/api/calls/CAlive/whisper", json={"text": "hi"}).status_code == 404   # call is over


def test_returning_callers_are_offered_their_usual(ctx):
    from receptionist.agent import system_prompt
    day = an_open_day(ctx.biz)
    ctx.store.create_booking(customer_name="Ravi", phone=CALLER, service="Beard trim",
                             start=datetime.combine(day, datetime.min.time()).replace(hour=11), minutes=15,
                             language="english", call_sid="x", is_free=lambda: True)
    assert "Your usual Beard trim?" in system_prompt(ctx)


def test_real_setup_wires_gemini_into_the_builder(settings, monkeypatch):
    """create_app() as main.py calls it: with only an API key, both chat and the builder use Gemini."""
    settings.google_api_key = "test-key"
    app = create_app(settings, background=False)
    page = TestClient(app).post("/api/businesses", json={"description": "x"})
    assert page.status_code == 400   # reached the builder (description too short), not "503 not configured"


def test_busy_gemini_retries_then_falls_back(monkeypatch):
    import asyncio as aio
    from receptionist.agent import call_with_fallback

    monkeypatch.setattr("receptionist.agent.asyncio.sleep", _no_sleep)

    class Busy(Exception):
        code = 503

    tried = []

    async def fn(model):
        tried.append(model)
        if model == "main":
            raise Busy("This model is currently experiencing high demand")
        return "ok from " + model

    assert aio.run(call_with_fallback(["main", "backup"], fn)) == "ok from backup"
    assert tried == ["main", "main", "backup"]

    async def broken(model):
        raise ValueError("bad request")       # not a busy error: fail straight away

    with pytest.raises(ValueError):
        aio.run(call_with_fallback(["main", "backup"], broken))


def test_sandbox_has_its_own_dashboard_and_never_promises_sms(settings):
    async def make_profile(description):
        return {"name": "Smile Dental", "type": "dental clinic",
                "hours": {d: "09:00-18:00" for d in ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]},
                "services": [{"name": "Cleaning", "minutes": 30, "price": 800}]}

    async def never(contents, config):
        raise AssertionError

    settings.dashboard_token = "secret"
    client = TestClient(create_app(settings, generate=never, background=False, make_profile=make_profile))
    biz_id = client.post("/api/businesses", json={"description": "Smile Dental cleaning 800"}).json()["id"]
    box = client.app.state  # noqa: F841
    assert client.get("/api/state").status_code == 401                         # the real dashboard needs the token
    page = client.get(f"/dashboard?biz={biz_id}").text
    assert "Smile Dental" in page and "const SANDBOX = true" in page
    state = client.get(f"/api/state?biz={biz_id}").json()
    assert state["business"] == "Smile Dental" and state["sandbox"] and not state["can_takeover"]
    assert client.get("/api/state?biz=bdeadbeef").status_code == 401         # unknown sandbox: no way in

    from receptionist.builder import Sandbox  # a booking from a web caller in a sandbox never claims an SMS
    from receptionist.notify import QuietNotifier
    from receptionist.tools import CallContext
    sb = Sandbox("b00000000", {"name": "X", "hours": {"monday": "09:00-18:00"}, "services": [{"name": "Cleaning", "minutes": 30, "price": 1}],
                               "timezone": "Asia/Kolkata"})
    ctx = CallContext("CA", "client:web-00000000", sb.biz, settings, sb.store, QuietNotifier())
    day = next_open_days(sb.biz, now_local(sb.biz).date() + timedelta(days=1))[0].isoformat()
    r = run_tool(ctx, "book_appointment", {"customer_name": "Ram", "service": "Cleaning", "date": day, "time": "10:00"})
    assert r["booked"] and r["sms_sent_to_caller"] is False


def test_expired_sandbox_never_falls_back_to_the_real_business(settings):
    async def never(contents, config):
        raise AssertionError

    client = TestClient(create_app(settings, generate=never, background=False))
    twiml = client.post("/twiml?browser=1", data={"From": "client:web-00000001", "biz": "b12345678"}).text
    assert "expired" in twiml and "<Hangup/>" in twiml and "Glow Studio" not in twiml and "ConversationRelay" not in twiml
    assert client.get("/api/businesses/b12345678").status_code == 404


def test_slow_gemini_moves_to_the_backup_model_quickly():
    import asyncio as aio
    import time as t
    from receptionist.agent import call_with_fallback, first_chunk_within

    async def stream(words):
        yield words

    async def open_stream(model):
        if model == "main":
            await aio.sleep(30)          # Gemini stuck: nobody should wait this long
        return stream(f"hello from {model}")

    async def fn(model):
        return await first_chunk_within(open_stream(model), 0.2)

    async def run():
        start = t.monotonic()
        chunks = [c async for c in await call_with_fallback(["main", "backup"], fn)]
        return chunks, t.monotonic() - start

    chunks, took = aio.run(run())
    assert chunks == ["hello from backup"] and took < 1.0


def test_caller_hears_something_while_swagat_checks_the_calendar(settings, tmp_path):
    from receptionist.agent import Agent
    from receptionist.config import load_business
    from receptionist.store import Store
    from receptionist.tools import CallContext

    biz = load_business()
    ctx = CallContext(call_sid="CAfill", caller=CALLER, biz=biz, settings=settings,
                      store=Store(str(tmp_path / "f.db")), notifier=__import__("receptionist.notify", fromlist=["x"]).QuietNotifier())
    replies = iter([model_turn(call("check_availability", service="Haircut", day="tomorrow")),
                    model_turn(text("We have five and six PM."))])

    async def generate(contents, config):
        return next(replies)

    heard = []

    async def on_text(t):
        heard.append(t)

    import asyncio as aio
    aio.run(Agent(ctx, generate, "m").respond("haircut tomorrow?", on_text=on_text))
    assert heard[0].startswith("One moment") and "".join(heard).endswith("five and six PM.")


# --- safety: who may connect, and what it may cost ---------------------------------------------

@pytest.fixture
def secured(settings):
    settings.validate_signature = True
    settings.twilio_account_sid, settings.twilio_auth_token = "AC" + "1" * 32, "secret"
    settings.twilio_phone_number, settings.dashboard_token = "+17312510297", "owner"
    return settings


def signed(url, params=None):
    from twilio.request_validator import RequestValidator
    return {"X-Twilio-Signature": RequestValidator("secret").compute_signature(url, params or {})}


async def _never(contents, config):
    raise AssertionError("Gemini should not be called")


def test_websocket_needs_twilios_signature_and_the_calls_own_key(secured):
    import re
    from starlette.websockets import WebSocketDisconnect

    app = create_app(secured, generate=_never, background=False)
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect):          # no signature
        with client.websocket_connect("/ws"):
            pass
    ok = signed("wss://example.test/ws")
    fake = {"type": "setup", "callSid": "CAfake", "from": CALLER, "to": "+17312510297"}
    for params in ({}, {"key": "guess"}):             # signed, but not for a call we answered
        with client.websocket_connect("/ws", headers=ok) as ws:
            ws.send_text(json.dumps({**fake, "customParameters": params}))
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
    assert app.state.store.recent_calls() == []

    form = {"CallSid": "CAreal", "From": CALLER, "To": "+17312510297", "Direction": "inbound"}
    xml = client.post("/twiml", data=form, headers=signed("https://example.test/twiml", form)).text
    key = re.search(r'name="key" value="([^"]+)"', xml)[1]
    with client.websocket_connect("/ws", headers=ok) as ws:
        ws.send_text(json.dumps({**fake, "callSid": "CAreal", "customParameters": {"key": key}}))
    assert [c["call_sid"] for c in app.state.store.recent_calls()] == ["CAreal"]
    with client.websocket_connect("/ws", headers=ok) as ws:   # a key works once
        ws.send_text(json.dumps({**fake, "callSid": "CAreal", "customParameters": {"key": key}}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()


def test_dashboard_is_never_open_on_a_real_deployment(secured):
    secured.dashboard_token = ""
    client = TestClient(create_app(secured, generate=_never, background=False))
    assert client.get("/api/state").status_code == 401
    assert client.get("/dashboard").status_code == 401
    secured.dashboard_token = "owner"
    assert client.get("/api/state?token=wrong").status_code == 401
    assert client.get("/api/state?token=owner").status_code == 200


def test_people_who_hide_their_number_never_share_bookings(settings):
    from receptionist.guard import caller_identity
    a, b = caller_identity("+266696687", "CA1"), caller_identity("anonymous", "CA2")
    assert a != b and caller_identity(CALLER, "CA3") == CALLER
    biz, store = load_business(), Store(settings.db_path)
    day = an_open_day(biz).isoformat()

    def ctx_for(who, sid):
        return CallContext(call_sid=sid, caller=who, biz=biz, settings=settings, store=store, notifier=Notifier(settings))

    r = run_tool(ctx_for(a, "CA1"), "book_appointment", {"customer_name": "Asha", "service": "Facial", "date": day, "time": "12:00"})
    assert r["booked"] and r["sms_sent_to_caller"] is False
    assert run_tool(ctx_for(b, "CA2"), "cancel_appointment", {"reference": r["reference"]})["cancelled"] is False
    # And we don't promise to call back a number we can't see.
    assert run_tool(ctx_for(b, "CA2"), "join_waitlist", {"customer_name": "Ravi", "service": "Facial", "date": day})["joined"] is False


def test_outbound_calls_and_texts_are_capped():
    from receptionist.guard import DailyCap, OverLimit
    cap = DailyCap("calls", total=3, each=2)
    cap.use("+1"), cap.use("+1")
    with pytest.raises(OverLimit):
        cap.use("+1")
    cap.use("+2")
    with pytest.raises(OverLimit):
        cap.use("+3")


def test_rate_limits_ignore_a_made_up_forwarded_address(monkeypatch):
    from receptionist.guard import client_ip
    monkeypatch.delenv("RENDER", raising=False)
    assert client_ip({"x-forwarded-for": "6.6.6.6, 1.2.3.4"}, "x") == "1.2.3.4"
    assert client_ip({"cf-connecting-ip": "6.6.6.6"}, "9.9.9.9") == "9.9.9.9"
    monkeypatch.setenv("RENDER", "true")
    assert client_ip({"cf-connecting-ip": "1.2.3.4", "x-forwarded-for": "6.6.6.6"}, "x") == "1.2.3.4"


def test_one_browser_token_cannot_place_endless_calls(settings):
    settings.browser_calls_per_visitor = 2
    client = TestClient(create_app(settings, generate=_never, background=False))
    replies = [client.post("/twiml?browser=1", data={"From": "client:web-00000009", "CallSid": f"CA{i}"}).text for i in range(3)]
    assert ["ConversationRelay" in r for r in replies] == [True, True, False]


def test_one_caller_cannot_fill_the_calendar_and_names_are_cleaned(ctx):
    from receptionist.tools import MAX_UPCOMING_PER_CALLER
    day = an_open_day(ctx.biz).isoformat()
    made = [run_tool(ctx, "book_appointment", {"customer_name": "Asha <b>http://x.co/1", "service": "Beard trim", "date": day,
                                               "time": f"{11 + i}:00"}) for i in range(MAX_UPCOMING_PER_CALLER + 1)]
    assert [m["booked"] for m in made] == [True] * MAX_UPCOMING_PER_CALLER + [False]
    assert "/" not in made[0]["name"] and "<" not in made[0]["name"] and len(made[0]["name"]) <= 40
    from receptionist.tools import clean_name
    assert clean_name("प्रिया शर्मा") == "प्रिया शर्मा" and clean_name("O'Brien") == "O'Brien" and clean_name("123") == ""


# --- calls that go wrong ----------------------------------------------------------------------

def test_a_read_back_the_caller_talked_over_does_not_count(ctx):
    from receptionist.agent import Agent
    ctx.confirm_required = True
    agent = Agent(ctx, None, "m")
    details = {"customer_name": "Asha", "service": "Facial", "date": an_open_day(ctx.biz).isoformat(), "time": "12:00"}
    line = "A facial tomorrow at twelve for Asha, shall I go ahead?"

    def read_back(turn):
        ctx.turn = turn
        r = run_tool(ctx, "book_appointment", details)
        agent.history.append(types.Content(role="model", parts=[text(line)]))
        return r

    assert read_back(1)["needs_confirmation"]
    agent.note_interruption("One moment. A facial tom")      # cut off before the time
    assert read_back(2).get("needs_confirmation")            # so it has to be read again
    agent.note_interruption("A facial tomorrow at twelve for Asha, shall I")   # "yes!" over the last words
    ctx.turn = 3
    assert run_tool(ctx, "book_appointment", details)["booked"]


def test_when_gemini_fails_the_caller_hears_an_apology_then_gets_help(settings, monkeypatch):
    async def _no_sleep(*a, **k):
        return None
    monkeypatch.setattr("receptionist.main.asyncio.sleep", _no_sleep)

    async def broken(contents, config):
        raise RuntimeError("Gemini is down")

    app = create_app(settings, generate=broken, background=False)
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CA1", "from": CALLER, "to": "+1"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello", "last": True}))
        assert "once more" in said(ws)
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello?", "last": True}))
        assert "call you back" in said(ws)
        assert json.loads(ws.receive_text())["type"] == "end"
    note = app.state.store.recent_messages()[0]
    assert note["urgent"] and note["phone"] == CALLER


def test_a_silent_caller_is_checked_on_then_let_go(settings, monkeypatch):
    async def _no_wait(*a, **k):
        return None
    settings.silence_seconds = -0.9   # makes the first check due straight away
    monkeypatch.setattr("receptionist.main.asyncio.sleep", _no_wait)
    with TestClient(create_app(settings, generate=_never, background=False)).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CA1", "from": CALLER, "to": "+1"}))
        assert said(ws) == "Are you still there?"
        assert "hang up" in said(ws)
        assert json.loads(ws.receive_text())["type"] == "end"


def test_a_broken_voice_session_is_not_a_dead_line(settings):
    settings.owner_phone, settings.twilio_phone_number = "+919811111111", "+17312510297"
    client = TestClient(create_app(settings, generate=_never, background=False))
    xml = client.post("/handoff", data={"SessionStatus": "failed", "ErrorCode": "64105", "From": CALLER}).text
    assert "problem on the line" in xml and "+919811111111" in xml


def test_offers_whose_call_was_lost_move_on(settings):
    from receptionist.waitlist import Waitlister
    biz, store, dialled = load_business(), Store(settings.db_path), []
    w = Waitlister(biz, settings, store, Notifier(settings), dialer=lambda to, oid: dialled.append(to) or "CA")
    w.run_inline = True
    day = an_open_day(biz)
    for n in ("1", "2"):
        store.add_waitlist(customer_name="P" + n, phone="+9198000000" + n, service="Facial", minutes=60, day=day.isoformat(),
                           earliest=None, latest=None, language="english")
    w.slot_freed(datetime.combine(day, datetime.min.time()).replace(hour=12), 60)
    assert w.close_stuck() == 0 and len(dialled) == 1
    with store._tx() as conn:
        conn.execute("UPDATE offers SET updated_at='2020-01-01T00:00:00'")
    assert w.close_stuck() == 1 and dialled[-1] == "+91980000002"


# --- "Watch it fill a slot" --------------------------------------------------------------------

@pytest.mark.parametrize("language", ["english", "hindi"])
def test_visitors_see_their_own_browser_ring_and_fill_the_slot(secured, monkeypatch, language):
    import re
    from receptionist.browser import BrowserCalls
    monkeypatch.setattr(BrowserCalls, "token", lambda self: {"token": "jwt", "identity": "web-00000000000000aa"})
    dialled = []
    replies = iter([model_turn(call("accept_offer")), model_turn(text("Done, see you then!"))])

    async def generate(contents, config):
        return next(replies)

    app = create_app(secured, generate=generate, background=False, dialer=lambda to, oid: dialled.append((to, oid)) or "CAoffer")
    client = TestClient(app)
    d = client.post("/api/demo", json={"name": "priya", "language": language}).json()
    assert d["status"] == "ready" and d["visitor"] == "Priya" and any(r["slot"] for r in d["rows"])
    box = app.state.builder.get(d["id"])
    box.waitlister.run_inline = True
    assert client.post(f"/api/demo/{d['id']}/cancel").json()["status"] == "calling"
    assert client.post(f"/api/demo/{d['id']}/cancel").status_code == 409
    to, offer = dialled[0]
    assert to == "client:web-00000000000000aa"

    url = f"/twiml?offer={offer}&biz={d['id']}"
    form = {"CallSid": "CAoffer", "From": "+17312510297", "To": to, "Direction": "outbound-api"}
    xml = client.post(url, data=form, headers=signed("https://example.test" + url, form)).text
    assert "Priya" in xml and "AI receptionist" in xml and f'name="biz" value="{d["id"]}"' in xml
    assert ("नमस्ते" in xml) == (language == "hindi")
    params = dict(re.findall(r'<Parameter name="(\w+)" value="([^"]+)"', xml))
    with client.websocket_connect("/ws", headers=signed("wss://example.test/ws")) as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CAoffer", "from": "+17312510297", "to": to,
                                 "direction": "outbound-api", "customParameters": params}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "yes please", "last": True}))
        reply = said(ws)
        assert ("हो गया" in reply and "बजे" in reply) if language == "hindi" else "See you then" in reply
    done = client.get(f"/api/demo/{d['id']}").json()
    assert done["status"] == "accepted" and done["seconds"]["accepted"] >= done["seconds"]["answered"] >= 0
    assert [r["name"] for r in done["rows"] if r["refilled"]] == ["Priya"]
    assert app.state.store.all_bookings(datetime(2000, 1, 1)) == []      # the real salon's calendar is untouched


def test_demo_businesses_can_only_ring_browsers(settings):
    from receptionist.waitlist import Waitlister
    w = Waitlister(load_business(), settings, Store(":memory:"), Notifier(settings), biz_id="b00000001")
    with pytest.raises(ValueError):
        w._twilio_dialer("+919800000001", 1)


def test_never_hangs_up_before_the_caller_hears_the_result(settings):
    import asyncio
    from datetime import timedelta
    replies = iter([
        model_turn(call("take_message", caller_name="Priya", message="Please call me")),
        model_turn(call("end_call")),
        model_turn(text("I've passed that on. Goodbye!"), call("end_call")),
    ])

    async def generate(contents, config):
        return next(replies)

    from receptionist.agent import Agent
    from receptionist.tools import CallContext, hindi_when
    ctx = CallContext(call_sid="CA1", caller=CALLER, biz=load_business(), settings=settings, store=Store(settings.db_path),
                      notifier=Notifier(settings))
    said_all = []

    async def hear(t):
        said_all.append(t)

    answer = asyncio.run(Agent(ctx, generate, "m").respond("tell them to call me", on_text=hear))
    assert "passed that on" in answer and [a["type"] for a in ctx.pending] == ["hangup"]
    now = datetime(2026, 12, 28, 18, 30)
    assert hindi_when(now + timedelta(days=1), now.date()) == "कल शाम 6 बजकर 30 मिनट"


# --- Speed ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("words, yes", [
    ("Yes.", True), ("yes please, book it", True), ("Haan ji", True), ("हाँ, बुक कर दीजिए।", True), ("ठीक है", True), ("go ahead", True),
    ("yes but at six", False), ("no", False), ("yes, and a facial", False), ("haan?", False), ("don't book it", False), ("नहीं", False),
    ("book it for Sunday", False), ("", False), ("please", False),
])
def test_only_a_plain_yes_skips_gemini(words, yes):
    from receptionist.agent import is_plain_yes
    assert is_plain_yes(words) is yes


@pytest.mark.parametrize("words, bye", [
    ("That's all, thank you. Bye.", True), ("That\u2019s all, bye", True), ("No, nothing else. Thanks!", True), ("Bas, thank you.", True),
    ("बस इतना ही, धन्यवाद।", True), ("ok bye", True), ("Thank you", False), ("bye, and one more thing", False),
    ("is that all?", False), ("that is good", False), ("No", False), ("", False), ("book a bus", False),
])
def test_only_a_plain_goodbye_skips_gemini(words, bye):
    from receptionist.agent import is_plain_bye
    assert is_plain_bye(words) is bye


def test_a_goodbye_always_hangs_up(settings):
    import asyncio
    hangup = [{"type": "hangup"}]
    agent, ctx = _agent(settings, [])                                  # no model call at all
    assert "Goodbye" in asyncio.run(agent.respond("That's all, thank you. Bye.")) and ctx.pending == hangup
    agent, ctx = _agent(settings, [model_turn(text("You're welcome. Goodbye!"))])   # Gemini forgot end_call
    asyncio.run(agent.respond("Thanks a lot for the help")); assert ctx.pending == hangup
    agent, ctx = _agent(settings, [model_turn(text("Goodbye!"), call("end_call"))])
    asyncio.run(agent.respond("Thanks a lot for the help")); assert ctx.pending == hangup   # once, not twice
    agent, ctx = _agent(settings, [model_turn(text("नमस्ते! बताइए।")), model_turn(text("नमस्ते!"))])
    asyncio.run(agent.respond("नमस्ते")); asyncio.run(agent.respond("हैलो")); assert ctx.pending == []   # that was a hello


def test_ending_or_transferring_without_a_word_is_never_silent(settings, monkeypatch):
    import asyncio
    from dataclasses import replace
    monkeypatch.setattr("receptionist.agent.ACK_AFTER", 0)          # "Okay." alone is not an answer
    agent, ctx = _agent(settings, [model_turn(call("end_call"))])
    assert "Goodbye" in asyncio.run(agent.respond("thanks, you were helpful", on_text=_sink)) and ctx.pending == [{"type": "hangup"}]
    agent, ctx = _agent(replace(settings, owner_phone="+919800000009"), [model_turn(call("transfer_to_human", reason="urgent"))])
    assert "connecting you to Meera" in asyncio.run(agent.respond("get me the owner", on_text=_sink))
    agent, ctx = _agent(settings, [model_turn()])
    assert "say that again" in asyncio.run(agent.respond("mumble", on_text=_sink)) and ctx.pending == []


def test_a_message_is_confirmed_and_not_turned_into_a_transfer(settings):
    import asyncio
    from dataclasses import replace
    agent, ctx = _agent(replace(settings, owner_phone="+919800000009"), [
        model_turn(call("take_message", caller_name="Priya", message="glasses"), call("transfer_to_human", reason="message")), model_turn()])
    assert "संदेश" in asyncio.run(agent.respond("मालिक को बता दीजिए कि मेरा चश्मा वहाँ रह गया है।", on_text=_sink))
    assert not [a for a in ctx.pending if a["type"] == "transfer"] and len(ctx.store.recent_messages()) == 1


def test_prompt_spells_out_the_next_days_hours(ctx):
    from receptionist.agent import system_prompt
    from receptionist.scheduling import now_local, opening_window
    day = now_local(ctx.biz).date() + timedelta(days=1)
    assert f"tomorrow is {day:%A, %d %B}, open {opening_window(ctx.biz, day)[0]:%I:%M %p} to {opening_window(ctx.biz, day)[1]:%I:%M %p}" in system_prompt(ctx)


async def _sink(_piece):
    pass


@pytest.mark.parametrize("words, hindi", [
    ("Kal subah gyarah baje men's haircut karwana hai.", True), ("मुझे facial चाहिए", True), ("Parking hai kya wahan?", True),
    ("I want a men's haircut tomorrow at 11", False), ("Can I do it today? Hi, me and Priya", False), ("yes", False),
])
def test_hindi_is_recognised_in_either_script(words, hindi):
    from receptionist.agent import sounds_hindi
    assert sounds_hindi(words) is hindi


def test_no_booking_under_a_placeholder_name(ctx):
    from receptionist.tools import book_appointment
    got = book_appointment(ctx, "Guest", "Facial", an_open_day(ctx.biz).isoformat(), "14:00")
    assert got["booked"] is False and "name" in got["reason"]


def test_practice_caller_gives_their_name_when_told_to(settings):
    from receptionist.selftest import CALLS, next_line
    hindi = next(c for c in CALLS if c.language == "hindi")
    assert next_line(hindi, "अपना नाम बता दीजिए ताकि मैं बुकिंग पूरी कर सकूँ।", [], []) == "मेरा नाम Priya है।"
    assert next_line(hindi, "क्या मैं यह बुक करूँ? और कृपया अपना नाम बता दीजिए।", [], []) == "हाँ, कर दीजिए। मेरा नाम Priya है।"


def test_bye_during_a_read_back_goes_to_gemini(settings):
    import asyncio
    args = dict(customer_name="Ravi", service="Haircut (men)", date=an_open_day(load_business()).isoformat(), time="17:00")
    agent, ctx = _agent(settings, [model_turn(call("book_appointment", **args)), model_turn(text("Shall I still book it?"))])
    asyncio.run(agent.respond("5 pm, Ravi"))
    assert asyncio.run(agent.respond("ok bye")) == "Shall I still book it?" and ctx.pending == []


def _agent(settings, script, **ctx):
    from receptionist.agent import Agent
    from receptionist.tools import CallContext

    async def generate(contents, config):
        return script.pop(0)

    c = CallContext(call_sid="CA1", caller=CALLER, biz=load_business(), settings=settings, store=Store(settings.db_path),
                    notifier=Notifier(settings), confirm_required=True, **ctx)
    return Agent(c, generate, "m"), c


def test_yes_after_the_read_back_books_without_another_model_call(settings):
    import asyncio
    day = an_open_day(load_business()).isoformat()
    args = dict(customer_name="Ravi", service="Haircut (men)", date=day, time="17:00")
    agent, ctx = _agent(settings, [model_turn(call("book_appointment", **args))])
    assert "men's haircut" in asyncio.run(agent.respond("5 pm, Ravi")) and not ctx.store.upcoming_for_phone(CALLER, datetime(2000, 1, 1))
    assert "Your reference is" in asyncio.run(agent.respond("yes please"))
    assert len(ctx.store.upcoming_for_phone(CALLER, datetime(2000, 1, 1))) == 1
    assert [c.role for c in agent.history][-2:] == ["user", "model"]


def test_a_yes_to_an_unheard_or_older_read_back_books_nothing(settings):
    import asyncio
    day = an_open_day(load_business()).isoformat()
    args = dict(customer_name="Ravi", service="Haircut (men)", date=day, time="17:00")
    agent, ctx = _agent(settings, [model_turn(call("book_appointment", **args)), model_turn(text("Sorry, which time?"))])
    asyncio.run(agent.respond("5 pm, Ravi"))
    agent.note_interruption("So that's a")
    assert asyncio.run(agent.respond("yes")) == "Sorry, which time?"
    assert not ctx.store.upcoming_for_phone(CALLER, datetime(2000, 1, 1))

    agent, ctx = _agent(settings, [model_turn(call("book_appointment", **args)), model_turn(text("Yes, there is parking.")),
                                   model_turn(text("Shall I book it?"))])
    asyncio.run(agent.respond("5 pm, Ravi"))
    asyncio.run(agent.respond("is there parking?"))
    assert asyncio.run(agent.respond("okay")) == "Shall I book it?"       # that okay was about the parking
    assert not ctx.store.upcoming_for_phone(CALLER, datetime(2000, 1, 1))


def test_a_slow_model_is_covered_by_a_word_and_a_second_model(settings, monkeypatch):
    import asyncio
    from receptionist import agent as ag
    monkeypatch.setattr(ag, "ACK_AFTER", 0.02)
    a, _ = _agent(settings, [])
    heard = []

    async def slow(contents, config):
        await asyncio.sleep(0.1)
        return model_turn(text("We open at ten."))

    async def hear(t):
        heard.append(t)

    a.generate = slow
    asyncio.run(a.respond("when do you open?", on_text=hear))
    assert heard[0].strip() in ag.ACK["english"] and heard[-1] == "We open at ten."

    asked = []

    async def fn(model):
        asked.append(model)
        await asyncio.sleep(1 if model == "main" else 0.01)
        return model

    assert asyncio.run(ag.fastest(["main", "spare"], fn, 0.02)) == "spare" and sorted(asked) == ["main", "main", "spare"]
    asked.clear()
    assert asyncio.run(ag.fastest(["quick", "spare"], fn, 0.5)) == "quick" and asked == ["quick"]


# --- Practice calls -------------------------------------------------------------------------------

def test_practice_calls_are_judged_by_the_calendar(settings):
    import asyncio
    from datetime import timedelta
    from receptionist.scheduling import now_local
    from receptionist.selftest import CALLS, run_call
    biz = load_business()
    day = (now_local(biz).date() + timedelta(days=1)).isoformat()
    first = CALLS[0]                                  # a men's haircut tomorrow at eleven

    def brain(time_booked):
        script = [model_turn(text("That's free. May I have your name?")),
                  model_turn(call("book_appointment", customer_name="Priya", service="Haircut (men)", date=day, time=time_booked)),
                  model_turn(text("Goodbye!"), call("end_call"))]

        async def generate(contents, config):
            return script.pop(0)
        return generate

    good = asyncio.run(run_call(first, biz, settings, brain("11:00")))
    assert good["passed"] and good["turns"] == 4 and "reference" in good["transcript"][5][1]
    bad = asyncio.run(run_call(first, biz, settings, brain("12:00")))
    assert not bad["passed"] and "12:00" in bad["problem"]
    assert len({(c.language, c.title) for c in CALLS}) == len(CALLS) >= 30


def test_only_the_owner_can_start_practice_calls(secured, monkeypatch, tmp_path):
    monkeypatch.setattr("receptionist.selftest.SAVED", tmp_path / "none.json")     # as if no run had been published
    async def generate(contents, config):
        return model_turn(text("Hello."))

    client = TestClient(create_app(secured, generate=generate, background=False))
    assert client.post("/api/selftest").status_code == 401
    assert client.get("/api/selftest").json()["done"] == 0 and "Practice calls" in client.get("/selftest").text


def test_a_stuck_request_is_rescued_by_any_model_that_works(caplog):
    """Seen live: the main model hung, the first backup refused, and nobody asked the others."""
    import asyncio
    from receptionist.agent import fastest
    asked = []

    async def fn(model):
        asked.append(model)
        if model == "main":
            await asyncio.sleep(5)
        if model == "broken":
            raise ValueError("400 not supported")
        return f"ok from {model}"

    assert asyncio.run(fastest(["main", "broken", "third"], fn, 0.01)) == "ok from third"
    assert "backup broken failed: ValueError 400 not supported" in caplog.text

    async def stuck_once(model):
        if model != "main":
            raise ValueError("no")
        asked.append("x")
        if asked.count("x") == 1:
            await asyncio.sleep(5)
        return "fresh request"

    assert asyncio.run(fastest(["main", "a", "b"], stuck_once, 0.01)) == "fresh request"


def test_words_speech_recognition_really_produced():
    from receptionist.agent import is_plain_bye, is_plain_yes
    assert is_plain_yes("हां, वह कर दीजिए.") and is_plain_yes("हां, book कर दीजिए.") and is_plain_bye("That's all by.")
    assert not is_plain_yes("वह नहीं") and not is_plain_bye("by tomorrow")


def test_practice_calls_catch_a_wrong_price(ctx):
    from receptionist.selftest import wrong_price
    biz = ctx.biz
    assert wrong_price("It is six hundred rupees for a facial.", "facial", biz) and wrong_price("फेशियल छह सौ रुपए का है", "फेशियल", biz)
    assert not wrong_price("A facial is nine hundred rupees.", "facial", biz) and not wrong_price("फेशियल नौ सौ रुपए", "फेशियल", biz)
    assert not wrong_price("Colour is one thousand eight hundred rupees.", "hair colour", biz)
    assert not wrong_price("Haircuts are three hundred or six hundred rupees.", "haircut", biz)


def test_a_message_without_a_name_is_not_reported_as_a_failure(ctx):
    from receptionist.tools import run_tool
    got = run_tool(ctx, "take_message", {"message": "left my glasses"})
    assert "ask the caller for their name" in got["next_step"] and not ctx.store.recent_messages()
    assert run_tool(ctx, "take_message", {"message": "left my glasses", "caller_name": "Priya"})["saved"]


def test_saved_practice_results_survive_a_restart(settings, tmp_path, monkeypatch):
    from receptionist import selftest
    monkeypatch.setattr(selftest, "SAVED", tmp_path / "r.json")
    (tmp_path / "r.json").write_text(json.dumps({"passed": 30, "done": 32, "started": "x", "running": True, "results": []}))
    got = selftest.SelfTest(load_business(), settings, None).summary()
    assert got["passed"] == 30 and got["running"] is False


def test_browser_demo_bookings_get_no_reminder_call(settings):
    from receptionist.reminders import Reminders
    biz, store, rang = load_business(), Store(settings.db_path), []
    b = store.create_booking(customer_name="Ram", phone="client:web-1", service="Facial", language="hindi", call_sid="x", minutes=60,
                             start=datetime.combine(an_open_day(biz), datetime.min.time()).replace(hour=14), is_free=lambda: True)
    r = Reminders(biz, settings, store, Notifier(settings), dialer=lambda *a: rang.append(a))
    r.run_inline = True
    assert r.remind(b["ref"]) is False and not rang


def test_models_that_do_not_exist_are_found_at_start_up():
    import asyncio
    from types import SimpleNamespace as NS
    from receptionist.agent import gemini_generate

    async def one():
        yield model_turn(text("ok"))

    async def stream(model, contents, config):
        if model == "gone":
            raise ValueError("404 models/gone is not found")
        if model == "picky" and config.thinking_config:
            raise ValueError("400 thinking level is not supported")
        if model == "busy":
            raise RuntimeError("503 UNAVAILABLE")
        return one()

    g = gemini_generate(NS(aio=NS(models=NS(generate_content_stream=stream))), "main", ["gone", "picky", "busy"])
    assert asyncio.run(g.check()) == {"main": True, "gone": False, "picky": True, "busy": True}


def test_practice_caller_accepts_an_offer_only_when_they_came_to_book():
    from receptionist.selftest import CALLS, next_line
    books = next(c for c in CALLS if c.title == "Books a facial" and c.language == "hinglish")
    asks = next(c for c in CALLS if c.title == "Asks the price")
    assert next_line(books, "दोपहर दो बजे फेशियल का स्लॉट खाली है। क्या आप इसे बुक करना चाहती हैं?", [], []) == "Haan ji."
    assert "धन्यवाद" in next_line(asks, "नौ सौ रुपये का है। क्या आप फेशियल बुक करना चाहती हैं?", [], [])
    assert "धन्यवाद" in next_line(asks, "स्लॉट खाली होते ही मैं आपको कॉल करूँगी।", [], [])


def test_practice_caller_says_yes_to_what_they_rang_for_and_no_more():
    from receptionist.selftest import CALLS, next_line
    def pick(title):
        return next(c for c in CALLS if c.title == title and c.language == "hinglish")
    assert next_line(pick("Moves a booking"), "क्या मैं आपकी बुकिंग को इस समय पर बदल दूँ?", [], []) == "Haan ji."
    assert next_line(pick("Cancels a booking"), "क्या आप कल वाले अपॉइंटमेंट को रद्द करना चाहती हैं?", [], []) == "Haan ji."
    for done in ("ठीक है, cancel हो गया। क्या कोई और समय चाहिए?", "Okay, that's cancelled. Would you like another time instead?",
                 "क्या मैं आपकी कुछ और मदद कर सकती हूँ?"):
        assert next_line(pick("Cancels a booking"), done, [], []) == "Bas, thank you."
    assert next_line(pick("Asks about parking"), "क्या आप अपॉइंटमेंट बुक करना चाहती हैं?", [], []) == "Bas, thank you."


@pytest.mark.parametrize("words", ["धन्यवाद.", "Thank you!", "ok, great, thanks"])
def test_thanks_after_taking_the_slot_never_loses_it(settings, words):
    """Seen live: "धन्यवाद" after the booking made Gemini accept again, and the caller heard someone else took it."""
    import asyncio
    from types import SimpleNamespace as NS
    from receptionist.tools import accept_offer, decline_offer
    start = datetime.combine(an_open_day(load_business()), datetime.min.time()).replace(hour=17)
    store = Store(settings.db_path)
    entry = store.add_waitlist(customer_name="Ram", phone=CALLER, service="Facial", minutes=60, day=start.date().isoformat(),
                               earliest=None, latest=None, language="hindi")
    finished = []
    line = NS(on_event=lambda *_: None, offer_finished=lambda *a: finished.append(a))
    agent, ctx = _agent(settings, [], offer={"id": 1, "entry": entry, "start": start}, waitlister=line, language="hindi")
    assert "हो गया" in asyncio.run(agent.respond("हां कर दीजिए.")) and ctx.settled
    assert asyncio.run(agent.respond(words)) == "धन्यवाद, नमस्ते!" and ctx.pending == [{"type": "hangup"}]
    assert accept_offer(ctx)["booked"] and "error" in decline_offer(ctx)       # even if Gemini tries again
    assert not finished and len(ctx.store.upcoming_for_phone(CALLER, datetime(2000, 1, 1))) == 1


@pytest.mark.parametrize("words, farewell", [("Daniabad.", True), ("धन्यवाद.", True), ("thank you", True), ("wait, cancel", False),
                                             ("नहीं रुकिए", False), ("what time?", False), ("can you make it six", False)])
def test_a_word_after_our_goodbye_does_not_restart_the_call(words, farewell):
    from receptionist.agent import only_a_farewell
    assert only_a_farewell(words) is farewell


def test_the_published_practice_run_is_complete():
    from receptionist.selftest import CALLS, SAVED
    run = json.loads(SAVED.read_text(encoding="utf-8"))
    assert run["done"] == run["planned"] == len(CALLS) == len(run["results"])
    assert run["passed"] == sum(r["passed"] for r in run["results"])
    assert [(r["title"], r["language"]) for r in run["results"]] == [(c.title, c.language) for c in CALLS]
