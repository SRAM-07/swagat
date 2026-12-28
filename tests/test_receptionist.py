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
    return next_open_days(biz, now_local(biz).date() + timedelta(days=1))[0]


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
        model_turn(text("Ravi जी, कल पाँच बजे haircut, book कर दूँ?")),   # read-back required first
        model_turn(call("book_appointment", customer_name="Ravi", service="Haircut (men)", date=day, time="17:00")),
        model_turn(text("हो गया! SMS आ रहा है।")),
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
        assert "book कर दूँ" in said(ws)
        assert client.get("/api/state").json()["bookings"] == []   # nothing booked before the yes
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "हाँ", "last": True}))
        assert "SMS" in said(ws)
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "बस, धन्यवाद", "last": True}))
        assert said(ws) == "धन्यवाद!"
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
        model_turn(text("Haircut at six for Ravi, shall I book it?")),
        model_turn(call("book_appointment", customer_name="Ravi", service="Haircut (men)", date=day, time="18:00")),
        model_turn(text("Booked.")),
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

    assert talk(CALLER, "CA1", ["book 6pm", "yes"]) == "One moment. Booked."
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
    assert reply == "One moment. Done, see you at six!"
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
        model_turn(text("Shall I cancel your six PM haircut?")),
        model_turn(call("cancel_appointment", reference="REF")),
        model_turn(text("No problem, I've cancelled it.")),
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
        assert "Shall I cancel" in said(ws)
        assert store.get_booking(ref)["status"] == "booked"      # not before the yes
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "haan", "last": True}))
        assert "cancelled" in said(ws)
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
    assert voice["outgoing"]["application_sid"] == b._app_sid and not voice.get("incoming", {}).get("allow")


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
              model_turn(text("Cleaning at ten for Asha, shall I book?")),
              model_turn(call("book_appointment", customer_name="Asha", service="Cleaning", date=day, time="10:00")),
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
    assert reply == "One moment. Booked!"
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
