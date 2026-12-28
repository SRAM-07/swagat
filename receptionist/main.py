"""FastAPI server: Twilio webhooks, the ConversationRelay WebSocket and the owner's dashboard."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timedelta
from html import escape
from xml.sax.saxutils import quoteattr

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .agent import Agent, gemini_generate
from .config import DAYS, Settings, load_business
from .notify import Notifier, QuietNotifier
from .scheduling import now_local
from .store import Store
from .tools import CallContext
from .waitlist import Waitlister
from .reminders import Reminders
from .browser import BrowserCalls
from .builder import Builder, gemini_profile_maker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("swagat")

LANGS = {"english": "en-IN", "hindi": "hi-IN"}


def create_app(settings: Settings | None = None, generate=None, business_file=None, dialer=None,
               reminder_dialer=None, background: bool = True, make_profile=None) -> FastAPI:
    settings = settings or Settings()
    biz = load_business(business_file)
    store = Store(settings.db_path, tz=biz.tz)
    notifier = Notifier(settings)
    waitlister = Waitlister(biz, settings, store, notifier, dialer=dialer)
    reminders = Reminders(biz, settings, store, notifier, dialer=reminder_dialer)
    browser = BrowserCalls(settings)
    live: dict[str, dict] = {}  # call SID -> the live call's context and controls
    greetings: dict[str, str] = {}  # CallSid -> welcome greeting, so it shows in the transcript

    if generate is None or (make_profile is None and settings.google_api_key):
        from google import genai

        if not settings.google_api_key:
            raise RuntimeError("Set GOOGLE_API_KEY (get one free at https://aistudio.google.com/app/apikey)")
        gclient = genai.Client(api_key=settings.google_api_key)
        generate = generate or gemini_generate(gclient, settings.gemini_model, settings.gemini_fallbacks)
        make_profile = make_profile or gemini_profile_maker(gclient, settings.gemini_model, settings.gemini_fallbacks)
    builder = Builder(make_profile)

    @asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(reminders.loop()) if background and settings.reminders else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Swagat AI receptionist", lifespan=lifespan)
    app.state.settings, app.state.biz, app.state.store = settings, biz, store
    app.state.waitlister = waitlister
    app.state.reminders = reminders



    # --- Twilio request signing ----------------------------------------------------

    async def verify_twilio(request: Request) -> dict:
        form = dict(await request.form())
        if settings.validate_signature and settings.twilio_auth_token:
            from twilio.request_validator import RequestValidator

            url = f"https://{settings.public_host}{request.url.path}"
            if request.url.query:
                url += f"?{request.url.query}"
            signature = request.headers.get("X-Twilio-Signature", "")
            if not RequestValidator(settings.twilio_auth_token).validate(url, form, signature):
                log.warning("Rejected request with a bad Twilio signature on %s", request.url.path)
                raise HTTPException(status_code=403, detail="bad signature")
        return form

    # --- Incoming call -----------------------------------------------------------------

    @app.post("/twiml")
    async def twiml(request: Request) -> Response:
        form = await verify_twilio(request)
        # For calls we place ourselves ("call me", waitlist offers), the customer is the number we dialled.
        outbound = form.get("Direction", "").startswith("outbound")
        caller = form.get("To", "") if outbound else form.get("From", "")
        name = store.last_name_for_phone(caller) if caller else None
        language, offer_param = "english", ""
        offer = waitlister.describe_offer(int(request.query_params["offer"])) if request.query_params.get("offer", "").isdigit() else None
        reminder_ref = request.query_params.get("reminder", "")
        reminder = store.get_booking(reminder_ref) if reminder_ref.isdigit() else None
        if reminder:
            if form.get("AnsweredBy", "").startswith(("machine", "fax")):
                reminders.finished(reminder["ref"], "no_answer")
                return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
                                media_type="text/xml")
            greeting, language = reminder_greeting(reminder)
            offer_param = f'\n      <Parameter name="reminder" value="{reminder["ref"]}" />'
        elif offer:
            if form.get("AnsweredBy", "").startswith(("machine", "fax")):
                waitlister.offer_finished(offer["id"], "no_answer")
                return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
                                media_type="text/xml")
            greeting, language = offer_greeting(offer)
            offer_param = f'\n      <Parameter name="offer" value="{offer["id"]}" />'
        elif form.get("biz") and not builder.get(form.get("biz")):
            # A visitor-made receptionist that no longer exists (e.g. the server restarted): say so, don't
            # quietly put the caller through to a different business.
            return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="Google.en-IN-Chirp3-HD-Kore">'
                                    'Sorry, this demo receptionist has expired. Please create it again on the page and call back.'
                                    '</Say><Hangup/></Response>', media_type="text/xml")
        elif builder.get(form.get("biz")):
            box = builder.get(form.get("biz"))
            greeting = (f"Namaste! Thanks for calling {box.biz.name}. I'm your new AI receptionist. "
                        f"Try booking something, in English or Hindi. How can I help?")
            offer_param = f'\n      <Parameter name="biz" value="{box.id}" />'
        elif request.query_params.get("browser") == "1" or caller.startswith("client:"):
            greeting = (f"Namaste! I'm Swagat, the AI receptionist for {biz.name}, a demo salon in Bengaluru. "
                        f"Try booking an appointment, in English or Hindi. How can I help?")
        elif name:
            greeting = f"Namaste {name.split()[0]}, welcome back to {biz.name}! How can I help you today?"
        else:
            greeting = (f"Namaste! Thanks for calling {biz.name}. You can talk to me in English or Hindi. "
                        f"How can I help you today?")
        if form.get("CallSid"):
            greetings[form["CallSid"]] = greeting
            while len(greetings) > 200:  # forget greetings of calls that never connected
                greetings.pop(next(iter(greetings)))
        s = settings
        lang_code = LANGS[language]
        stt_lang = f" transcriptionLanguage={quoteattr(s.transcription_language)}" if s.transcription_language else ""
        # Help speech recognition with the words this business hears all day.
        hb = builder.get(form.get("biz")).biz if builder.get(form.get("biz")) else biz
        hints = ",".join([hb.name, "appointment", "booking", "waitlist", "cancel", "reschedule"]
                         + [sv.name.split(" (")[0] for sv in hb.services])
        first_voice = s.hindi_voice if language == "hindi" else s.english_voice
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect action={quoteattr(f"https://{s.public_host}/handoff")}>
    <ConversationRelay url={quoteattr(s.ws_url)} welcomeGreeting={quoteattr(greeting)}
        language="{lang_code}" ttsProvider={quoteattr(s.tts_provider)} voice={quoteattr(first_voice)}
        transcriptionProvider={quoteattr(s.transcription_provider)} speechModel={quoteattr(s.speech_model)}{stt_lang}
        interruptible="any" dtmfDetection="true" hints={quoteattr(hints)}>{offer_param}
      <Language code="en-IN" ttsProvider={quoteattr(s.tts_provider)} voice={quoteattr(s.english_voice)}
          transcriptionProvider={quoteattr(s.transcription_provider)} speechModel={quoteattr(s.speech_model)} />
      <Language code="hi-IN" ttsProvider={quoteattr(s.tts_provider)} voice={quoteattr(s.hindi_voice)}
          transcriptionProvider={quoteattr(s.transcription_provider)} speechModel={quoteattr(s.speech_model)} />
    </ConversationRelay>
  </Connect>
</Response>"""
        return Response(content=xml, media_type="text/xml")

    def offer_greeting(offer: dict) -> tuple[str, str]:
        entry, start = offer["entry"], offer["start"]
        today = now_local(biz).date()
        first = entry["customer_name"].split()[0]
        if entry.get("language") == "hindi":
            day = "आज" if start.date() == today else "कल" if start.date() == today + timedelta(days=1) else start.strftime("%d/%m")
            hour = start.hour % 12 or 12
            part = "सुबह" if start.hour < 12 else "दोपहर" if start.hour < 16 else "शाम"
            mins = f" {start.minute}" if start.minute else ""
            return (f"नमस्ते {first} जी, मैं {biz.name} से Swagat बोल रही हूँ। आप waitlist पर थे। "
                    f"{day} {part} {hour}{mins} बजे {entry['service']} का slot अभी खाली हुआ है। क्या आप यह लेना चाहेंगे?", "hindi")
        day = "today" if start.date() == today else "tomorrow" if start.date() == today + timedelta(days=1) else start.strftime("%A")
        when = start.strftime("%I:%M %p").lstrip("0").replace(":00", "")
        return (f"Hi {first}, this is Swagat from {biz.name}. You were on our waitlist, and a {entry['service']} "
                f"slot just opened {day} at {when}. Would you like it?", "english")

    def reminder_greeting(b: dict) -> tuple[str, str]:
        start = datetime.fromisoformat(b["start"])
        today = now_local(biz).date()
        first = b["customer_name"].split()[0]
        if b.get("language") == "hindi":
            day = "आज" if start.date() == today else "कल" if start.date() == today + timedelta(days=1) else start.strftime("%d/%m")
            hour = start.hour % 12 or 12
            part = "सुबह" if start.hour < 12 else "दोपहर" if start.hour < 16 else "शाम"
            mins = f" {start.minute}" if start.minute else ""
            return (f"नमस्ते {first} जी, मैं {biz.name} से Swagat बोल रही हूँ। {day} {part} {hour}{mins} बजे आपका "
                    f"{b['service']} का appointment है। क्या आप आ रहे हैं?", "hindi")
        day = "today" if start.date() == today else "tomorrow" if start.date() == today + timedelta(days=1) else start.strftime("on %A")
        when = start.strftime("%I:%M %p").lstrip("0").replace(":00", "")
        return (f"Hi {first}, this is Swagat from {biz.name}, with a quick reminder about your {b['service']} "
                f"{day} at {when}. Are you still coming?", "english")

    @app.post("/reminder-status")
    async def reminder_status(request: Request) -> Response:
        form = await verify_twilio(request)
        ref = request.query_params.get("reminder", "")
        if ref.isdigit():
            reminders.finished(ref, "no_answer" if form.get("CallStatus", "") != "completed" else "no_decision")
        return Response(status_code=204)

    @app.post("/offer-status")
    async def offer_status(request: Request) -> Response:
        form = await verify_twilio(request)
        oid = request.query_params.get("offer", "")
        if oid.isdigit():
            # Any call that ends without a yes or no (no answer, busy, hung up) moves on to the next person.
            status = form.get("CallStatus", "")
            waitlister.offer_finished(int(oid), "no_answer" if status != "completed" else "no_decision")
        return Response(status_code=204)

    # --- After the AI part of the call ends ---------------------------------------------

    @app.post("/handoff")
    async def handoff(request: Request) -> Response:
        form = await verify_twilio(request)
        try:
            data = json.loads(form.get("HandoffData") or "{}")
        except json.JSONDecodeError:
            data = {}
        if data.get("action") == "transfer" and settings.owner_phone:
            caller_id = settings.twilio_phone_number or form.get("To", "")
            xml = (f'<?xml version="1.0" encoding="UTF-8"?><Response>'
                   f'<Dial callerId={quoteattr(caller_id)} timeout="25">{escape(settings.owner_phone)}</Dial>'
                   f'<Say voice="Google.en-IN-Chirp3-HD-Kore">Sorry, no one could pick up. We will call you back soon.</Say>'
                   f'</Response>')
        else:
            xml = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'
        return Response(content=xml, media_type="text/xml")

    # --- Live conversation -------------------------------------------------------------

    @app.websocket("/ws")
    async def conversation(ws: WebSocket) -> None:
        await ws.accept()
        ctx: CallContext | None = None
        agent: Agent | None = None
        task: asyncio.Task | None = None
        limit_task: asyncio.Task | None = None

        async def send(payload: dict) -> None:
            await ws.send_text(json.dumps(payload, ensure_ascii=False))

        async def switch_voice() -> None:
            """Apply language switches right away, so the next sentence uses the right voice."""
            assert ctx
            keep = []
            for a in ctx.pending:
                if a["type"] == "language":
                    code = LANGS[a["language"]]
                    msg = {"type": "language", "ttsLanguage": code}
                    if not settings.transcription_language:  # with "multi" we keep listening for both
                        msg["transcriptionLanguage"] = code
                    await send(msg)
                else:
                    keep.append(a)
            ctx.pending = keep

        async def speak(piece: str) -> None:
            await send({"type": "text", "token": piece, "last": False})

        async def reply_to(text: str) -> None:
            assert ctx and agent
            ctx.store.append_turn(ctx.call_sid, "caller", text)
            answer = await agent.respond(text, on_text=speak, on_tools=switch_voice)
            await send({"type": "text", "token": "", "last": True})
            ctx.store.append_turn(ctx.call_sid, "agent", answer)
            await switch_voice()
            actions, ctx.pending = ctx.pending, []
            for a in actions:
                if a["type"] in {"transfer", "hangup"}:
                    # Let the last sentence finish playing before Twilio leaves the relay.
                    await asyncio.sleep(min(8.0, 1.5 + len(answer) / 14))
                    ctx.store.end_call(ctx.call_sid, language=ctx.language, outcome=ctx.outcome or "completed")
                    handoff_data = {"action": "transfer" if a["type"] == "transfer" else "hangup",
                                    "reason": a.get("reason", "")}
                    await send({"type": "end", "handoffData": json.dumps(handoff_data)})
                    return

        async def end_after(seconds: int) -> None:
            """Public browser demo calls are kept short."""
            await asyncio.sleep(seconds)
            await send({"type": "text", "token": "That's all the time we have for this demo. Thank you for trying Swagat!", "last": True})
            await asyncio.sleep(5)
            await send({"type": "end", "handoffData": json.dumps({"action": "hangup", "reason": "demo time limit"})})

        async def takeover() -> None:
            """The owner pressed "Take over": hand the caller to the owner's phone."""
            assert ctx
            await stop(task)
            ctx.outcome = "taken over by owner"
            line = (f"एक सेकंड, मैं आपको {ctx.biz.owner_name} से जोड़ रही हूँ।" if ctx.language == "hindi"
                    else f"One moment please, I'm connecting you to {ctx.biz.owner_name}.")
            await send({"type": "text", "token": line, "last": True})
            ctx.store.append_turn(ctx.call_sid, "agent", line)
            await asyncio.sleep(3)
            ctx.store.end_call(ctx.call_sid, language=ctx.language, outcome=ctx.outcome)
            await send({"type": "end", "handoffData": json.dumps({"action": "transfer", "reason": "owner took over"})})

        async def stop(t: asyncio.Task | None) -> None:
            """Cancel the reply in progress and wait until it has tidied up."""
            if t and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

        try:
            while True:
                message = json.loads(await ws.receive_text())
                kind = message.get("type")
                if kind == "setup":
                    outbound = str(message.get("direction", "")).startswith("outbound")
                    caller = message.get("to", "") if outbound else message.get("from", "")
                    params = message.get("customParameters") or {}
                    box = builder.get(str(params.get("biz", "")))
                    if box:  # a visitor-made demo business: its own calendar, no SMS, no transfers, no outbound calls
                        ctx = CallContext(call_sid=message["callSid"], caller=caller, biz=box.biz,
                                          settings=replace(settings, owner_phone=""), store=box.store,
                                          notifier=QuietNotifier(), waitlister=None, confirm_required=True)
                    else:
                        ctx = CallContext(call_sid=message["callSid"], caller=caller, biz=biz, settings=settings,
                                          store=store, notifier=notifier, waitlister=waitlister, confirm_required=True)
                    offer_id = str((message.get("customParameters") or {}).get("offer", ""))
                    if offer_id.isdigit():
                        ctx.offer = waitlister.describe_offer(int(offer_id))
                        if ctx.offer and ctx.offer["entry"].get("language") == "hindi":
                            ctx.language = "hindi"
                    reminder_ref = str((message.get("customParameters") or {}).get("reminder", ""))
                    if reminder_ref.isdigit():
                        ctx.reminder = store.get_booking(reminder_ref)
                        if ctx.reminder and ctx.reminder.get("language") == "hindi":
                            ctx.language = "hindi"
                    agent = Agent(ctx, generate, settings.gemini_model)
                    ctx.store.start_call(ctx.call_sid, caller)
                    live[ctx.call_sid] = {"ctx": ctx, "takeover": takeover}
                    if caller.startswith("client:"):
                        limit_task = asyncio.create_task(end_after(settings.browser_call_max_seconds))
                    if ctx.call_sid in greetings:
                        ctx.store.append_turn(ctx.call_sid, "agent", greetings.pop(ctx.call_sid))
                    log.info("Call %s from %s", ctx.call_sid, caller)
                elif kind == "prompt" and ctx and agent:
                    text = (message.get("voicePrompt") or "").strip()
                    if not text:
                        continue
                    await stop(task)
                    task = asyncio.create_task(reply_to(text))
                elif kind == "dtmf" and ctx and agent:
                    digit = message.get("digit", "")
                    await stop(task)
                    task = asyncio.create_task(reply_to(f"(The caller pressed {digit} on the keypad.)"))
                elif kind == "interrupt" and agent and ctx:
                    was_speaking = bool(task and not task.done())
                    await stop(task)
                    heard = message.get("utteranceUntilInterrupt", "").strip()
                    agent.note_interruption(heard)
                    if was_speaking and heard:
                        ctx.store.append_turn(ctx.call_sid, "agent", heard + " …")
                elif kind == "error":
                    log.error("ConversationRelay error: %s", message.get("description"))
        except WebSocketDisconnect:
            pass
        finally:
            if task and not task.done():
                task.cancel()
            if limit_task and not limit_task.done():
                limit_task.cancel()
            if ctx:
                live.pop(ctx.call_sid, None)
                if ctx.offer:
                    waitlister.offer_finished(ctx.offer["id"], "no_decision")
                if ctx.reminder:
                    reminders.finished(ctx.reminder["ref"], "no_decision")
                ctx.store.end_call(ctx.call_sid, language=ctx.language, outcome=ctx.outcome or "completed")
                log.info("Call %s ended (%s)", ctx.call_sid, ctx.outcome or "completed")

    # --- "Call me": Swagat rings a phone and starts the same conversation ----------------

    @app.post("/api/call-me")
    async def call_me(request: Request) -> JSONResponse:
        check_token(request)
        if not settings.dashboard_token:
            raise HTTPException(status_code=403, detail="set DASHBOARD_TOKEN to use call-me")
        data = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        to = str(data.get("to") or settings.owner_phone).replace(" ", "")
        if not re.fullmatch(r"\+[1-9]\d{7,14}", to):
            raise HTTPException(status_code=400, detail="phone number must look like +919876543210")
        if not (settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_phone_number):
            raise HTTPException(status_code=503, detail="Twilio is not configured")
        from twilio.rest import Client

        def place_call():
            client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
            return client.calls.create(to=to, from_=settings.twilio_phone_number,
                                       url=f"https://{settings.public_host}/twiml", time_limit=600)

        try:
            call = await asyncio.to_thread(place_call)
        except Exception as e:  # noqa: BLE001 - show Twilio's reason to the owner
            log.exception("call-me to %s failed", to)
            raise HTTPException(status_code=502, detail=f"Twilio refused the call: {getattr(e, 'msg', str(e))}")
        log.info("call-me: calling %s (%s)", to, call.sid)
        return JSONResponse({"calling": to, "sid": call.sid})

    # --- Owner dashboard ---------------------------------------------------------------

    def check_token(request: Request) -> None:
        if settings.dashboard_token and request.query_params.get("token") != settings.dashboard_token:
            raise HTTPException(status_code=401, detail="add ?token=... to the URL")

    def scope(request: Request):
        """Whose dashboard: a visitor-made sandbox (its private ID is the key) or the real business (token)."""
        box = builder.get(request.query_params.get("biz"))
        if box:
            return box.store, box.biz, box
        check_token(request)
        return store, biz, None

    @app.get("/api/state")
    async def state(request: Request) -> JSONResponse:
        store, biz, box = scope(request)  # noqa: F841 - shadow the real business for sandboxes
        now = now_local(biz)
        today = now.replace(hour=0, minute=0)
        days = []
        for i in range(7):
            d = (today + timedelta(days=i)).date()
            h = biz.hours.get(DAYS[d.weekday()])
            days.append({"date": d.isoformat(), "open": h[0].strftime("%H:%M") if h else None,
                         "close": h[1].strftime("%H:%M") if h else None})
        return JSONResponse({
            "business": biz.name,
            "now": now.isoformat(),
            "capacity": biz.capacity,
            "prices": {sv.name: sv.price for sv in biz.services},
            "days": days,
            "bookings": store.all_bookings(today - timedelta(days=1)),
            "messages": store.recent_messages(),
            "calls": store.recent_calls(),
            "waitlist": store.recent_waitlist(),
            "live": [sid for sid, e in live.items() if e["ctx"].store is store],
            "can_takeover": bool(settings.owner_phone) and not box,
            "sandbox": bool(box),
            "offers": store.recent_offers(),
        })

    @app.post("/api/bookings/{ref}/cancel")
    async def owner_cancel(ref: str, request: Request) -> JSONResponse:
        """The owner cancels from the dashboard (e.g. the customer phoned or messaged)."""
        st, _, box = scope(request)
        b = st.get_booking(ref)
        if not b or not st.cancel_booking(ref):
            raise HTTPException(status_code=404, detail="no active booking with that reference")
        if not box:  # sandboxes never notify anyone or phone a waitlist
            notifier.booking_changed("cancelled by owner", b)
            waitlister.slot_freed(datetime.fromisoformat(b["start"]), b["minutes"])
        return JSONResponse({"cancelled": ref})

    @app.post("/api/bookings/{ref}/remind")
    async def owner_remind(ref: str, request: Request) -> JSONResponse:
        """The owner presses "Remind now" (also handy for demos)."""
        check_token(request)
        if not reminders.remind(ref, force=True):
            raise HTTPException(status_code=404, detail="no active booking with that reference")
        return JSONResponse({"reminding": ref})

    # --- Public "Talk to Swagat" page -----------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    @app.get("/try", response_class=HTMLResponse)
    async def landing() -> HTMLResponse:
        from .landing import render_landing

        return HTMLResponse(render_landing(biz, settings, browser_ready=browser.available and settings.browser_calls))

    @app.get("/static/twilio-voice.min.js")
    async def voice_sdk() -> Response:
        path = Path(__file__).parent / "static" / "twilio-voice-2.19.2.min.js"
        return Response(path.read_bytes(), media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=86400"})

    @app.post("/api/browser-token")
    async def browser_token(request: Request) -> JSONResponse:
        if not (settings.browser_calls and browser.available):
            raise HTTPException(status_code=503, detail="Browser calls are not set up on this server.")
        ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
        reason = browser.allow(ip)
        if reason:
            raise HTTPException(status_code=429, detail=reason)
        try:
            return JSONResponse(await asyncio.to_thread(browser.token))
        except Exception:  # noqa: BLE001
            log.exception("could not create a browser token")
            raise HTTPException(status_code=502, detail="Could not start the call. Please try the phone number instead.")

    @app.get("/api/session/{identity}")
    async def browser_session(identity: str, request: Request) -> JSONResponse:
        """What happened in one visitor's browser call: their transcript and bookings only."""
        if not re.fullmatch(r"web-[0-9a-f]{8}", identity):
            raise HTTPException(status_code=404)
        who = "client:" + identity
        box = builder.get(request.query_params.get("biz"))
        st, bz = (box.store, box.biz) if box else (store, biz)
        calls = [c for c in st.recent_calls(50) if c["phone"] == who]
        bookings = [{k: b[k] for k in ("ref", "customer_name", "service", "start", "status", "language")}
                    for b in st.all_bookings(now_local(bz).replace(hour=0, minute=0)) if b["phone"] == who]
        waiting = [{k: w[k] for k in ("customer_name", "service", "day", "status")}
                   for w in st.recent_waitlist() if w["phone"] == who]
        return JSONResponse({"calls": [{"transcript": c["transcript"], "ended": bool(c["ended_at"]),
                                        "outcome": c["outcome"], "language": c["language"]} for c in calls[:1]],
                             "bookings": bookings, "waitlist": waiting})

    @app.post("/api/businesses")
    async def create_business(request: Request) -> JSONResponse:
        """Create your own receptionist: describe the business, get a working demo receptionist."""
        if not builder.make_profile:
            raise HTTPException(status_code=503, detail="This server can't create receptionists right now.")
        ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
        if not builder.allow(ip):
            raise HTTPException(status_code=429, detail="You've made a few already. Please wait a bit before the next one.")
        data = await request.json()
        try:
            box = await builder.create(str(data.get("description", "")))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception:  # noqa: BLE001
            log.exception("could not create a business")
            raise HTTPException(status_code=502, detail="Couldn't build it this time. Please try again.")
        return JSONResponse({"id": box.id, "profile": box.profile})

    @app.get("/api/businesses/{biz_id}")
    async def get_business(biz_id: str) -> JSONResponse:
        box = builder.get(biz_id)
        if not box:
            raise HTTPException(status_code=404, detail="This receptionist has expired.")
        return JSONResponse({"id": box.id, "profile": box.profile})

    # --- Owner controls for a live call ----------------------------------------------------

    @app.post("/api/calls/{call_sid}/whisper")
    async def whisper(call_sid: str, request: Request) -> JSONResponse:
        """The owner types a hint; Swagat follows it from its next sentence. The caller doesn't hear it."""
        check_token(request)
        entry = live.get(call_sid)
        if not entry:
            raise HTTPException(status_code=404, detail="That call has ended.")
        note = str((await request.json()).get("text", "")).strip()[:300]
        if not note:
            raise HTTPException(status_code=400, detail="Type something to whisper.")
        ctx = entry["ctx"]
        ctx.owner_notes.append(note)
        ctx.store.append_turn(call_sid, "owner", note)
        return JSONResponse({"ok": True})

    @app.post("/api/calls/{call_sid}/takeover")
    async def take_over(call_sid: str, request: Request) -> JSONResponse:
        """Connect the caller to the owner's phone right now."""
        check_token(request)
        entry = live.get(call_sid)
        if not entry:
            raise HTTPException(status_code=404, detail="That call has ended.")
        if not settings.owner_phone:
            raise HTTPException(status_code=400, detail="Set OWNER_PHONE on the server to take over calls.")
        asyncio.create_task(entry["takeover"]())
        return JSONResponse({"ok": True})

    # --- Owner dashboard (token-protected) -------------------------------------------------

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        _, bz, box = scope(request)
        from .dashboard import PAGE

        page = PAGE.replace("{{BUSINESS}}", escape(bz.name)).replace("{{OWNER_PHONE}}", "" if box else escape(settings.owner_phone))
        return HTMLResponse(page.replace("{{SANDBOX}}", "true" if box else "false"))

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True}

    return app
