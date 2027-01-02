"""FastAPI server: Twilio webhooks, the ConversationRelay WebSocket and the owner's dashboard."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from dataclasses import replace
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timedelta
from html import escape
from xml.sax.saxutils import quoteattr

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .agent import Agent, gemini_generate, only_a_farewell
from .config import DAYS, Settings, load_business, load_profile
from .notify import Notifier, QuietNotifier
from .scheduling import now_local
from .selftest import SelfTest
from .store import Store
from .tools import CallContext, clean_name
from .waitlist import Waitlister
from .reminders import Reminders
from .browser import BrowserCalls
from .builder import Builder, Sandbox, gemini_profile_maker, stage_demo
from .guard import CallKeys, DailyCap, OverLimit, caller_identity, client_ip

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("swagat")


class HideTokens(logging.Filter):
    """The dashboard's token travels in its URL: keep it out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(re.sub(r"token=[^&\s]+", "token=***", a) if isinstance(a, str) else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(HideTokens())


async def timer(seconds: float) -> None:
    """Wait for a deadline that may be cancelled. (Kept apart from the short pauses that let speech finish.)"""
    loop = asyncio.get_running_loop()
    done = loop.create_future()
    handle = loop.call_later(seconds, lambda: done.done() or done.set_result(None))
    try:
        await done
    finally:
        handle.cancel()


LANGS = {"english": "en-IN", "hindi": "hi-IN"}


def create_app(settings: Settings | None = None, generate=None, business_file=None, dialer=None,
               reminder_dialer=None, background: bool = True, make_profile=None) -> FastAPI:
    settings = settings or Settings()
    biz = load_business(business_file)
    business_profile = load_profile(business_file)
    store = Store(settings.db_path, tz=biz.tz)
    notifier = Notifier(settings)
    call_cap = DailyCap("calls", settings.outbound_calls_per_day, settings.outbound_calls_per_number)
    waitlister = Waitlister(biz, settings, store, notifier, dialer=dialer, cap=call_cap)
    reminders = Reminders(biz, settings, store, notifier, dialer=reminder_dialer, cap=call_cap)
    call_keys = CallKeys()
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
    selftest = SelfTest(biz, settings, generate)

    @asynccontextmanager
    async def lifespan(_app):
        async def tidy() -> None:
            while True:
                await asyncio.sleep(60)
                try:
                    await asyncio.to_thread(waitlister.close_stuck)
                except Exception:  # noqa: BLE001
                    log.exception("could not tidy up offers")

        async def check_models() -> None:
            app.state.models = await generate.check()

        tasks = []
        if background and hasattr(generate, "check"):
            tasks.append(asyncio.create_task(check_models()))
        if background:
            tasks.append(asyncio.create_task(tidy()))
            if settings.reminders:
                tasks.append(asyncio.create_task(reminders.loop()))
        yield
        for t in tasks:
            t.cancel()

    app = FastAPI(title="Swagat AI receptionist", lifespan=lifespan)
    app.state.settings, app.state.biz, app.state.store = settings, biz, store
    app.state.waitlister = waitlister
    app.state.models = {}
    app.state.reminders = reminders
    app.state.builder = builder

    def open_box(box: Sandbox) -> Sandbox:
        """Give a demo business its own waitlist caller, which can only ring browsers on our page."""
        box.waitlister = Waitlister(box.biz, settings, box.store, QuietNotifier(), dialer=dialer, cap=call_cap,
                                    biz_id=box.id, on_event=box.mark)
        return box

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

    def ws_signature_ok(ws: WebSocket) -> bool:
        """Twilio signs the WebSocket handshake with the same scheme as webhooks."""
        from twilio.request_validator import RequestValidator

        signature = ws.headers.get("x-twilio-signature", "")
        validator = RequestValidator(settings.twilio_auth_token)
        base = f"{settings.public_host}{ws.url.path}"
        return bool(signature) and any(validator.validate(u, {}, signature)
                                       for u in (f"wss://{base}", f"wss://{base}/", f"https://{base}"))

    # --- Incoming call -----------------------------------------------------------------

    @app.post("/twiml")
    async def twiml(request: Request) -> Response:
        form = await verify_twilio(request)
        biz_id = form.get("biz") or request.query_params.get("biz", "")
        box = builder.get(biz_id)
        # For calls we place ourselves ("call me", waitlist offers), the customer is the number we dialled.
        outbound = form.get("Direction", "").startswith("outbound")
        caller = caller_identity(form.get("To", "") if outbound else form.get("From", ""), form.get("CallSid", ""))
        if not outbound and (len(live) >= settings.max_live_calls
                             or (caller.startswith("client:") and not browser.may_call(caller))):
            log.warning("turned away a call from %s (%d live)", caller, len(live))
            return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="Google.en-IN-Chirp3-HD-Kore">'
                                    'Sorry, all our lines are busy right now. Please try again in a few minutes.'
                                    '</Say><Hangup/></Response>', media_type="text/xml")
        name = store.last_name_for_phone(caller) if caller else None
        language, offer_param = "english", ""
        caller_list = box.waitlister if box else waitlister
        offer = caller_list.describe_offer(int(request.query_params["offer"])) if request.query_params.get("offer", "").isdecimal() else None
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
                caller_list.offer_finished(offer["id"], "no_answer")
                return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
                                media_type="text/xml")
            greeting, language = offer_greeting(offer, box.biz if box else biz)
            offer_param = f'\n      <Parameter name="offer" value="{offer["id"]}" />'
            if box:
                offer_param += f'\n      <Parameter name="biz" value="{box.id}" />'
        elif biz_id and not box:
            # A visitor-made receptionist that no longer exists (e.g. the server restarted): say so, don't
            # quietly put the caller through to a different business.
            return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="Google.en-IN-Chirp3-HD-Kore">'
                                    'Sorry, this demo receptionist has expired. Please create it again on the page and call back.'
                                    '</Say><Hangup/></Response>', media_type="text/xml")
        elif box:
            greeting = (f"Namaste! Thanks for calling {box.biz.name}. I'm your new AI receptionist. "
                        f"Try booking something, in English or Hindi. How can I help?")
            offer_param = f'\n      <Parameter name="biz" value="{box.id}" />'
        elif request.query_params.get("browser") == "1" or caller.startswith("client:"):
            greeting = (f"Namaste! I'm Swagat, the AI receptionist for {biz.name}, a demo salon in Bengaluru. "
                        f"Try booking an appointment, in English or Hindi. How can I help?")
        elif name:
            greeting = (f"Namaste {name.split()[0]}, welcome back to {biz.name}! This is Swagat, the AI receptionist. "
                        f"How can I help you today?")
        else:
            greeting = (f"Namaste! Thanks for calling {biz.name}. I'm Swagat, the AI receptionist. "
                        f"You can talk to me in English or Hindi. "
                        f"How can I help you today?")
        if form.get("CallSid"):
            greetings[form["CallSid"]] = greeting
            while len(greetings) > 200:  # forget greetings of calls that never connected
                greetings.pop(next(iter(greetings)))
        s = settings
        lang_code = LANGS[language]
        stt_lang = f" transcriptionLanguage={quoteattr(s.transcription_language)}" if s.transcription_language else ""
        # Help speech recognition with the words this business hears all day.
        hb = box.biz if box else biz
        hints = ",".join([hb.name, "appointment", "booking", "waitlist", "cancel", "reschedule"]
                         + [sv.name.split(" (")[0] for sv in hb.services])
        offer_param += f'\n      <Parameter name="key" value={quoteattr(call_keys.issue(form.get("CallSid", "")))} />'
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

    def offer_greeting(offer: dict, biz=biz) -> tuple[str, str]:
        entry, start = offer["entry"], offer["start"]
        today = now_local(biz).date()
        first = entry["customer_name"].split()[0]
        if entry.get("language") == "hindi":
            day = "आज" if start.date() == today else "कल" if start.date() == today + timedelta(days=1) else start.strftime("%d/%m")
            hour = start.hour % 12 or 12
            part = "सुबह" if start.hour < 12 else "दोपहर" if start.hour < 16 else "शाम"
            mins = f" {start.minute}" if start.minute else ""
            return (f"नमस्ते {first} जी, मैं {biz.name} की AI receptionist, Swagat बोल रही हूँ। आप waitlist पर थे। "
                    f"{day} {part} {hour}{mins} बजे {entry['service']} का slot अभी खाली हुआ है। क्या आप यह लेना चाहेंगे?", "hindi")
        day = "today" if start.date() == today else "tomorrow" if start.date() == today + timedelta(days=1) else start.strftime("%A")
        when = start.strftime("%I:%M %p").lstrip("0").replace(":00", "")
        return (f"Hi {first}, this is Swagat, the AI receptionist at {biz.name}. You were on our waitlist, and a {entry['service']} "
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
            return (f"नमस्ते {first} जी, मैं {biz.name} की AI receptionist, Swagat बोल रही हूँ। {day} {part} {hour}{mins} बजे आपका "
                    f"{b['service']} का appointment है। क्या आप आ रहे हैं?", "hindi")
        day = "today" if start.date() == today else "tomorrow" if start.date() == today + timedelta(days=1) else start.strftime("on %A")
        when = start.strftime("%I:%M %p").lstrip("0").replace(":00", "")
        return (f"Hi {first}, this is Swagat, the AI receptionist at {biz.name}, with a quick reminder about your {b['service']} "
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
        box = builder.get(request.query_params.get("biz"))
        if request.query_params.get("biz") and not box:
            return Response(status_code=204)  # that demo has expired
        if oid.isdecimal():
            # Any call that ends without a yes or no (no answer, busy, hung up) moves on to the next person.
            status = form.get("CallStatus", "")
            (box.waitlister if box else waitlister).offer_finished(int(oid), "no_answer" if status != "completed" else "no_decision")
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
        elif form.get("SessionStatus") == "failed":
            # The voice session broke. Never leave the caller with a dead line.
            log.error("ConversationRelay session failed: %s %s", form.get("ErrorCode"), form.get("ErrorMessage"))
            dial = (f'<Dial callerId={quoteattr(settings.twilio_phone_number)} timeout="25">{escape(settings.owner_phone)}</Dial>'
                    if settings.owner_phone and not form.get("From", "").startswith("client:") else "")
            xml = (f'<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="Google.en-IN-Chirp3-HD-Kore">'
                   f'Sorry, we have a problem on the line. {"Let me connect you to a person." if dial else "Please call again in a minute."}'
                   f'</Say>{dial}<Hangup/></Response>')
        else:
            xml = '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'
        return Response(content=xml, media_type="text/xml")

    # --- Live conversation -------------------------------------------------------------

    @app.websocket("/ws")
    async def conversation(ws: WebSocket) -> None:
        checked = bool(settings.validate_signature and settings.twilio_auth_token)
        if checked and settings.validate_ws_signature and not ws_signature_ok(ws):
            log.warning("Rejected a WebSocket with a bad Twilio signature")
            await ws.close(code=1008)
            return
        await ws.accept()
        ctx: CallContext | None = None
        agent: Agent | None = None
        task: asyncio.Task | None = None
        limit_task: asyncio.Task | None = None
        silence_task: asyncio.Task | None = None
        warm_task: asyncio.Task | None = None
        failures = 0
        leaving = False     # a call we made is settled and we've said goodbye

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

        def in_language(english: str, hindi: str) -> str:
            return hindi if ctx and ctx.language == "hindi" else english

        async def say(line: str) -> None:
            """Something the server says by itself, outside the conversation with Gemini."""
            assert ctx
            await send({"type": "text", "token": line, "last": True})
            ctx.store.append_turn(ctx.call_sid, "agent", line)

        async def finish(action: str, reason: str, outcome: str) -> None:
            assert ctx
            ctx.outcome = ctx.outcome or outcome
            ctx.store.end_call(ctx.call_sid, language=ctx.language, outcome=ctx.outcome)
            await send({"type": "end", "handoffData": json.dumps({"action": action, "reason": reason})})

        async def watch_silence(after: str) -> None:
            """If the caller goes quiet, check on them once, then say goodbye instead of holding the line."""
            nonlocal leaving
            if ctx and ctx.settled:  # we called them and it's done: a short pause means they're done too
                await timer(5 + len(after) / 13)
                leaving = True
                await say(in_language("Thank you, goodbye!", "धन्यवाद, नमस्ते!"))
                await asyncio.sleep(3)
                await finish("hangup", "all done", "completed")
                return
            await timer(1 + len(after) / 14 + settings.silence_seconds)
            await say(in_language("Are you still there?", "क्या आप लाइन पर हैं?"))
            await timer(2 + settings.silence_seconds)
            await say(in_language("I can't hear you, so I'll hang up now. Please call again any time. Goodbye!",
                                  "आपकी आवाज़ नहीं आ रही, इसलिए मैं फ़ोन रख रही हूँ। कृपया फिर से कॉल कीजिए। नमस्ते!"))
            await asyncio.sleep(6)
            await finish("hangup", "caller went quiet", "caller went quiet")

        def listen_for_silence(after: str = "", on: bool = True) -> None:
            nonlocal silence_task
            if silence_task and not silence_task.done():
                silence_task.cancel()
            silence_task = asyncio.create_task(watch_silence(after)) if on else None

        async def recover() -> None:
            """Gemini and its backups failed. The caller must never hear a dead line."""
            nonlocal failures
            assert ctx
            failures += 1
            if failures == 1:
                await say(in_language("Sorry, I missed that. Could you say it once more?",
                                      "माफ़ कीजिए, मैं सुन नहीं पाई। क्या आप एक बार फिर बोलेंगे?"))
                listen_for_silence()
                return
            ctx.store.add_message(caller_name=ctx.store.last_name_for_phone(ctx.caller) or "Caller", phone=ctx.caller,
                                  message="Swagat had a technical problem during this call. Please call them back.",
                                  urgent=True, call_sid=ctx.call_sid)
            ctx.notifier.sms_owner(f"Swagat had a technical problem on a call from {ctx.caller}. Please call them back.")
            if ctx.settings.owner_phone and not ctx.caller.startswith("client:"):
                await say(in_language(f"I'm sorry, I'm having trouble. Let me connect you to {ctx.biz.owner_name}.",
                                      f"माफ़ कीजिए, कुछ दिक्कत आ रही है। मैं आपको {ctx.biz.owner_name} से जोड़ रही हूँ।"))
                await asyncio.sleep(5)
                await finish("transfer", "technical problem", "technical problem")
            else:
                await say(in_language("I'm sorry, I'm having trouble right now. I've left a note for the shop to call you back. Goodbye!",
                                      "माफ़ कीजिए, अभी कुछ दिक्कत आ रही है। मैंने दुकान को बता दिया है, वे आपको कॉल करेंगे। नमस्ते!"))
                await asyncio.sleep(7)
                await finish("hangup", "technical problem", "technical problem")

        async def reply_to(text: str) -> None:
            nonlocal failures
            assert ctx and agent
            ctx.store.append_turn(ctx.call_sid, "caller", text)
            try:
                answer = await agent.respond(text, on_text=speak, on_tools=switch_voice)
            except WebSocketDisconnect:
                raise
            except Exception:  # noqa: BLE001
                log.exception("call %s: could not answer", ctx.call_sid)
                await recover()
                return
            failures = 0
            await send({"type": "text", "token": "", "last": True})
            ctx.store.append_turn(ctx.call_sid, "agent", answer)
            await switch_voice()
            actions, ctx.pending = ctx.pending, []
            for a in actions:
                if a["type"] in {"transfer", "hangup"}:
                    # Let the last sentence finish playing before Twilio leaves the relay.
                    await asyncio.sleep(min(12.0, 1.5 + len(answer) / 13))
                    ctx.store.end_call(ctx.call_sid, language=ctx.language, outcome=ctx.outcome or "completed")
                    handoff_data = {"action": "transfer" if a["type"] == "transfer" else "hangup",
                                    "reason": a.get("reason", "")}
                    await send({"type": "end", "handoffData": json.dumps(handoff_data)})
                    return
            listen_for_silence(answer)

        async def end_after(seconds: int, demo: bool) -> None:
            """No call runs forever: browser demos are kept short, and phone calls have a generous cap."""
            await timer(seconds)
            listen_for_silence(on=False)
            await stop(task)
            await say("That's all the time we have for this demo. Thank you for trying Swagat!" if demo else
                      in_language("I'm sorry, I have to end this call here. Please call again if you need anything else. Goodbye!",
                                  "माफ़ कीजिए, मुझे यह कॉल यहीं ख़त्म करनी होगी। ज़रूरत हो तो फिर से कॉल कीजिए। नमस्ते!"))
            await asyncio.sleep(6)
            await finish("hangup", "time limit", "completed")

        async def takeover() -> None:
            """The owner pressed "Take over": hand the caller to the owner's phone."""
            assert ctx
            listen_for_silence(on=False)
            await stop(task)
            ctx.outcome = "taken over by owner"
            line = (f"एक सेकंड, मैं आपको {ctx.biz.owner_name} से जोड़ रही हूँ।" if ctx.language == "hindi"
                    else f"One moment please, I'm connecting you to {ctx.biz.owner_name}.")
            await send({"type": "text", "token": line, "last": True})
            ctx.store.append_turn(ctx.call_sid, "agent", line)
            await asyncio.sleep(3)
            ctx.store.end_call(ctx.call_sid, language=ctx.language, outcome=ctx.outcome)
            await send({"type": "end", "handoffData": json.dumps({"action": "transfer", "reason": "owner took over"})})

        async def keep_warm() -> None:
            """Connections to Gemini close after about 15 quiet seconds, and callers do pause to think."""
            while True:
                await generate.warm()
                await timer(12)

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
                    params = message.get("customParameters") or {}
                    call_sid = str(message.get("callSid", ""))
                    if checked and not call_keys.redeem(call_sid, params.get("key", "")):
                        log.warning("Closed a WebSocket that no Twilio call asked for (%s)", call_sid)
                        await ws.close(code=1008)
                        return
                    outbound = str(message.get("direction", "")).startswith("outbound")
                    caller = caller_identity(message.get("to", "") if outbound else message.get("from", ""), call_sid)
                    box = builder.get(str(params.get("biz", "")))
                    if box:  # a demo business: its own calendar, no SMS, no transfers, and it only ever rings browsers
                        ctx = CallContext(call_sid=message["callSid"], caller=caller, biz=box.biz,
                                          settings=replace(settings, owner_phone=""), store=box.store,
                                          notifier=QuietNotifier(), waitlister=box.waitlister, confirm_required=True)
                    else:
                        ctx = CallContext(call_sid=message["callSid"], caller=caller, biz=biz, settings=settings,
                                          store=store, notifier=notifier, waitlister=waitlister, confirm_required=True)
                    offer_id = str((message.get("customParameters") or {}).get("offer", ""))
                    if offer_id.isdecimal():
                        ctx.offer = ctx.waitlister.describe_offer(int(offer_id))
                        ctx.waitlister.on_event("answered")
                        if ctx.offer and ctx.offer["entry"].get("language") == "hindi":
                            ctx.language = "hindi"
                    reminder_ref = str((message.get("customParameters") or {}).get("reminder", ""))
                    if reminder_ref.isdecimal() and not box:
                        ctx.reminder = store.get_booking(reminder_ref)
                        if ctx.reminder and ctx.reminder.get("language") == "hindi":
                            ctx.language = "hindi"
                    agent = Agent(ctx, generate, settings.gemini_model)
                    ctx.store.start_call(ctx.call_sid, caller)
                    live[ctx.call_sid] = {"ctx": ctx, "takeover": takeover}
                    demo = caller.startswith("client:")
                    limit_task = asyncio.create_task(end_after(
                        settings.browser_call_max_seconds if demo else settings.phone_call_max_seconds, demo))
                    greeting = greetings.pop(ctx.call_sid, "")
                    agent.opening = greeting
                    if hasattr(generate, "warm"):
                        warm_task = asyncio.create_task(keep_warm())
                    if greeting:
                        ctx.store.append_turn(ctx.call_sid, "agent", greeting)
                    listen_for_silence(greeting)
                    log.info("Call %s from %s", ctx.call_sid, caller)
                elif kind == "prompt" and ctx and agent:
                    text = (message.get("voicePrompt") or "").strip()
                    if not text:
                        continue
                    if leaving and only_a_farewell(text):
                        ctx.store.append_turn(ctx.call_sid, "caller", text)
                        continue    # both sides have said goodbye: let the call end, don't start again
                    leaving = False
                    listen_for_silence(on=False)
                    await stop(task)
                    task = asyncio.create_task(reply_to(text))
                elif kind == "dtmf" and ctx and agent:
                    digit = str(message.get("digit", ""))[:1]
                    listen_for_silence(on=False)
                    await stop(task)
                    task = asyncio.create_task(reply_to(f"(The caller pressed {digit} on the keypad.)"))
                elif kind == "interrupt" and agent and ctx:
                    was_speaking = bool(task and not task.done())
                    await stop(task)
                    heard = message.get("utteranceUntilInterrupt", "").strip()
                    agent.note_interruption(heard)
                    if was_speaking and heard:
                        ctx.store.append_turn(ctx.call_sid, "agent", heard + " …")
                    listen_for_silence()  # a cough can interrupt too: don't wait forever for words
                elif kind == "error":
                    log.error("ConversationRelay error: %s", message.get("description"))
        except WebSocketDisconnect:
            pass
        finally:
            if task and not task.done():
                task.cancel()
            for t in (limit_task, silence_task, warm_task):
                if t and not t.done():
                    t.cancel()
            if ctx:
                live.pop(ctx.call_sid, None)
                if ctx.offer:
                    ctx.waitlister.offer_finished(ctx.offer["id"], "no_decision")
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
        try:
            call_cap.use(to)
        except OverLimit as e:
            raise HTTPException(status_code=429, detail=str(e))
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
        if not settings.dashboard_token:
            if settings.twilio_auth_token:  # a real deployment: customers' details must never be open to everyone
                raise HTTPException(status_code=401, detail="set DASHBOARD_TOKEN on the server to use the dashboard")
            return
        if not secrets.compare_digest(request.query_params.get("token", "").encode(), settings.dashboard_token.encode()):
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
        if not box:  # demo businesses never notify anyone, and their waitlist only rings browsers
            notifier.booking_changed("cancelled by owner", b)
        (box.waitlister if box else waitlister).slot_freed(datetime.fromisoformat(b["start"]), b["minutes"])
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
        return JSONResponse(await visitor_token(request))

    async def visitor_token(request: Request) -> dict:
        reason = browser.allow(client_ip(request.headers, request.client.host if request.client else ""))
        if reason:
            raise HTTPException(status_code=429, detail=reason)
        try:
            return await asyncio.to_thread(browser.token)
        except Exception:  # noqa: BLE001
            log.exception("could not create a browser token")
            raise HTTPException(status_code=502, detail="Could not start the call. Please try the phone number instead.")

    # --- "Watch Swagat fill a slot": the visitor is on the waitlist, and their own browser rings ------

    def demo_box(demo_id: str) -> Sandbox:
        box = builder.get(demo_id)
        if not box or not box.demo:
            raise HTTPException(status_code=404, detail="This demo has expired. Please start it again.")
        return box

    @app.post("/api/demo")
    async def demo_start(request: Request) -> JSONResponse:
        if not (settings.browser_calls and browser.available):
            raise HTTPException(status_code=503, detail="Browser calls are not set up on this server.")
        data = await request.json()
        token = await visitor_token(request)
        box = open_box(builder.add({**business_profile, "capacity": 1}))
        stage_demo(box, clean_name(str(data.get("name", ""))[:80]) or "Guest", token["identity"],
                   "hindi" if data.get("language") == "hindi" else "english")
        return JSONResponse({**token, "id": box.id, **demo_view(box)})

    @app.post("/api/demo/{demo_id}/cancel")
    async def demo_cancel(demo_id: str) -> JSONResponse:
        """Rohan cancels. From here on Swagat works by itself."""
        box = demo_box(demo_id)
        if not box.store.cancel_booking(box.demo["ref"]):
            raise HTTPException(status_code=409, detail="That booking is already cancelled.")
        box.mark("cancelled")
        box.waitlister.slot_freed(datetime.fromisoformat(box.demo["start"]), box.demo["minutes"])
        return JSONResponse(demo_view(box))

    @app.get("/api/demo/{demo_id}")
    async def demo_state(demo_id: str) -> JSONResponse:
        return JSONResponse(demo_view(demo_box(demo_id)))

    def demo_view(box: Sandbox) -> dict:
        d, marks = box.demo, box.marks
        offers = box.store.recent_offers(1)
        start = marks.get("cancelled")
        calls = box.store.recent_calls(1)
        rows = [{"time": b["start"], "name": b["customer_name"], "status": b["status"], "slot": b["start"] == d["start"],
                 "refilled": bool(offers) and b["ref"] == offers[0]["booking_ref"]}
                for b in box.store.all_bookings(datetime.fromisoformat(d["start"]).replace(hour=0, minute=0))]
        return {"business": box.biz.name, "service": d["service"], "price": d["price"], "start": d["start"],
                "booked_by": d["booked_by"], "visitor": d["visitor"], "rows": rows,
                "status": offers[0]["status"] if offers else ("cancelled" if start else "ready"),
                "ref": offers[0]["booking_ref"] if offers else None,
                "seconds": {k: round(v - start, 1) for k, v in marks.items()} if start else {},
                "elapsed": round(time.time() - start, 1) if start else 0,
                "transcript": calls[0]["transcript"] if calls else []}

    @app.get("/api/session/{identity}")
    async def browser_session(identity: str, request: Request) -> JSONResponse:
        """What happened in one visitor's browser call: their transcript and bookings only."""
        if not re.fullmatch(r"web-[0-9a-f]{8,32}", identity):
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
        if not builder.allow(client_ip(request.headers, request.client.host if request.client else "")):
            raise HTTPException(status_code=429, detail="You've made a few already. Please wait a bit before the next one.")
        data = await request.json()
        try:
            box = open_box(await builder.create(str(data.get("description", ""))))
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

    # --- Practice calls against the real model --------------------------------------------

    @app.get("/selftest", response_class=HTMLResponse)
    async def selftest_page() -> HTMLResponse:
        from .selftest import PAGE

        return HTMLResponse(PAGE)

    @app.get("/api/selftest")
    async def selftest_results() -> JSONResponse:
        return JSONResponse(selftest.summary())

    @app.post("/api/selftest")
    async def selftest_start(request: Request) -> JSONResponse:
        check_token(request)
        if selftest.running:
            raise HTTPException(status_code=409, detail="a run is already going")
        app.state.selftest_task = asyncio.create_task(selftest.run())
        return JSONResponse({"started": True})

    @app.get("/health")
    async def health() -> dict:
        models = app.state.models
        return {"ok": True, **({"models_ready": f"{sum(models.values())} of {len(models)}"} if models else {})}

    return app
