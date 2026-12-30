# Swagat: a bilingual AI phone receptionist

Swagat answers the phone for small Indian businesses (salons, clinics, coaching centres) in **English or Hindi**, books and changes appointments against real opening hours and capacity, takes messages, transfers to the owner when it should, and texts the caller a confirmation. The owner watches every call live on a dashboard.

Built for the **Twilio Voice AI Hackathon** (Track 1: The Voice AI Agent) with **Twilio ConversationRelay** and **Google Gemini**.

## Try it

- **In your browser:** open the live page and press **Talk to Swagat**. It uses your microphone through the Twilio Voice JavaScript SDK and goes through exactly the same ConversationRelay path as a phone call.
- **Watch it fill a slot:** on the same page, join a full salon's waitlist and cancel someone else's booking. Swagat notices, rings your browser by itself, and books you when you say yes, while a clock shows how long the slot stood empty.
- **With your own business:** on the same page, describe any shop in a sentence ("Smile Dental, cleaning ₹800 30 min, open 9 to 6"). Gemini builds a receptionist for it in seconds and you can talk to it right away. Each one is a private sandbox with its own empty calendar.
- **By phone:** call **+1 (731) 251-0297**.

The browser demo sets itself up: the server creates its own TwiML App and a signing key on first use. Calls are rate-limited and capped at five minutes.

## Why

Most small shops in India miss calls while they are busy with a customer, and many callers are more comfortable in Hindi than English. A missed call is a lost booking. Swagat picks up every call, in the caller's language, and does the actual work instead of just answering questions.

## What it does on a call

- **Switches language mid-call.** Start in English, say something in Hindi, and the voice and speech recognition switch to Hindi (Devanagari replies spoken by a Hindi voice). Switch back any time.
- **Fills cancelled slots by itself.** When a slot is full, callers can join a waitlist. The moment a booking is cancelled, Swagat **phones the waitlisted customers one by one** ("a 6 PM slot just opened, want it?") and books the first one who says yes. Voicemail and missed calls are skipped automatically, and it never rings more than three people for one slot.
- **Calls customers the day before.** Every evening Swagat phones tomorrow's customers: "quick reminder about your haircut tomorrow at 6, still coming?" They can confirm, cancel or move it by voice, and a cancellation goes straight to the waitlist. No answer means an SMS reminder instead. The owner can also press **Remind** on any booking.
- **Books real slots.** Checks opening hours, service length, how many chairs are free and the booking window. It never offers a time it has not checked, and re-checks the slot at the moment of booking, so two callers cannot get the same chair.
- **Knows returning callers.** Greets them by name and knows their upcoming bookings.
- **Cancels and reschedules safely.** Callers can only change bookings made from their own number. A failed reschedule keeps the original booking.
- **The owner can step in live.** While a call is happening, the dashboard lets the owner *whisper* an instruction ("offer 10% off today") that Swagat follows from its next sentence, or press *Take over* to be connected to the caller.
- **Remembers regulars.** Returning callers are greeted by name and offered "your usual".
- **Takes messages and transfers.** Messages (with an urgent flag) go to the owner by SMS. If the caller insists on a person, the call is transferred to the owner's phone.
- **Natural, fast voice.** Replies are streamed sentence by sentence from Gemini, so the caller hears the first words almost at once. One female voice (Google Chirp 3 HD "Kore") speaks both Indian English and Hindi, and Deepgram nova-3 handles speech recognition.
- **Quick to answer.** A plain "yes" to a read-back is acted on at once, without another model call. Read-backs and confirmations are spoken by the server, so they are instant and always match the calendar. If Gemini is slow, Swagat says a short word and asks a second model at the same time.
- **Handles interruptions.** If the caller talks over it, it stops, and remembers only what the caller actually heard.
- **Confirms by SMS** with the booking reference and address.
- **Live dashboard** for the owner: bookings, messages and full call transcripts, updating every few seconds.

## How it works

```
Caller ──► Twilio number ──► POST /twiml ──► <ConversationRelay> (speech-to-text, text-to-speech, en-IN + hi-IN)
                                                    │  WebSocket /ws (text in, text out)
                                                    ▼
                                           FastAPI server (this repo)
                                           ├─ Gemini: conversation + tool calls
                                           ├─ Tools: availability, book, cancel, reschedule, waitlist,
                                           │         message, transfer, switch language, hang up
                                           ├─ Waitlist auto-fill: outbound offer calls on cancellation
                                           ├─ SQLite: bookings, messages, call logs
                                           ├─ Twilio SMS: confirmations and owner alerts
                                           └─ Optional Google Sheets mirror
```

- `receptionist/main.py`: webhooks, the ConversationRelay WebSocket, transfer handoff, dashboard API.
- `receptionist/agent.py`: system prompt and the Gemini tool-calling loop.
- `receptionist/tools.py`: the actions, with all checks done in code, not left to the model.
- `receptionist/scheduling.py`: hours, capacity and free-slot logic.
- `receptionist/waitlist.py`: outbound offer calls that refill cancelled slots.
- `receptionist/reminders.py`: day-before reminder calls with an SMS fallback.
- `receptionist/builder.py`: "create your own receptionist": a description in, a safe, bounded business profile out.
- `receptionist/selftest.py`: practice calls against the real model, judged by what ends up in the calendar.
- `receptionist/guard.py`: spending limits, caller identity and the one-time keys that tie a WebSocket to a real call.
- `receptionist/browser.py` and `landing.py`: the public page and "Talk to Swagat" browser calls.
- `receptionist/static/`: the Twilio Voice JavaScript SDK (Apache-2.0, licence included).
- `business.yaml`: everything about the business. Edit it to use Swagat for any shop.

## Run it

You need Python 3.10+, a Twilio account with a phone number (ConversationRelay needs an upgraded account), a free [Gemini API key](https://aistudio.google.com/app/apikey) and [ngrok](https://ngrok.com/).

```bash
git clone <this repo> && cd swagat
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # then fill it in

ngrok http 8080                                      # in a second terminal
# put the ngrok host (without https://) in PUBLIC_HOST in .env
python main.py
```

In the Twilio Console, open your phone number and under **A call comes in** set **Webhook**, **HTTP POST**, to `https://<PUBLIC_HOST>/twiml`. Call the number.

Open `https://<PUBLIC_HOST>/dashboard?token=<DASHBOARD_TOKEN>` to watch calls live.

### Or deploy free on Render

In [Render](https://render.com), choose **New + → Blueprint**, pick this repo, and fill in the keys it asks for. Render sets the public host name automatically. Then set the Twilio webhook to `https://<your-app>.onrender.com/twiml`. Free Render apps sleep when idle, so have a free uptime service request `/health` every 10 minutes. The SQLite file on a free app is cleared by each deploy.

Run the tests (no Twilio or Gemini needed, Gemini is replaced by a scripted stand-in):

```bash
pytest -q
```

### Practice calls against the real model

The unit tests replace Gemini. To see how the real model does, open the dashboard, press **Practice calls**, then **Run**. Thirty-two scripted callers (14 English, 10 Hindi, 8 Hinglish) book, change their minds, cancel, join the waitlist and try to trick it. A call passes only if the right thing is in the calendar at the end. Results, transcripts and reply times are public at `/selftest`. Speech recognition and the voice are not part of this test.

## Try saying

- "I want a men's haircut tomorrow evening."
- "मुझे शनिवार को facial book करना है।"
- "Can you move my booking to Sunday morning?"
- "Is there parking?"
- "I need to speak to the owner, it's about a bad haircut."

## Safety

- **Only Twilio can talk to it.** Webhooks and the call's WebSocket are checked against Twilio's signature, and each WebSocket also needs a one-time key handed out in that call's signed TwiML.
- **Nothing is booked on a half-heard sentence.** If the caller cuts off most of the read-back, the pending booking is dropped and Swagat reads it out again before accepting a yes.
- **It says it is an AI** in every greeting, inbound and outbound.
- **Hidden numbers stay separate.** Callers who withhold their number never see each other's bookings.
- **It has a budget.** Call length, calls at once, outbound calls and texts are capped, per day and per number.
- **It fails politely.** If Gemini stops answering, Swagat apologises, then takes an urgent message for the owner and transfers the call or says goodbye. Silent callers are asked if they are still there.
- **Known limit:** a caller is recognised by caller ID, which can be faked on the phone network. A shop with sensitive bookings should add a check such as a texted code.

## Notes

- SMS from a US Twilio number to Indian mobiles can be filtered by Indian carriers. Bookings are saved either way, and the SMS result is logged.
- Swagat gives no medical, legal or financial advice and never discusses other customers.

## License

MIT, see [LICENSE](LICENSE).
