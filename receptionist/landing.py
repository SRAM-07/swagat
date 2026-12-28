"""Public page: what Swagat is, and a button to talk to it from the browser."""

from __future__ import annotations

from html import escape

from .config import Business, Settings


def _pretty_phone(number: str) -> str:
    n = number.strip()
    if n.startswith("+1") and len(n) == 12:
        return f"+1 ({n[2:5]}) {n[5:8]}-{n[8:]}"
    return n


def render_landing(biz: Business, settings: Settings, browser_ready: bool) -> str:
    phone = settings.public_phone_display or _pretty_phone(settings.twilio_phone_number)
    phone_html = (f'or call <a href="tel:{escape(settings.twilio_phone_number)}">{escape(phone)}</a>' if phone else "")
    services = " · ".join(f"{escape(s.name)} ₹{s.price}" for s in biz.services[:3])
    return (PAGE.replace("{{BUSINESS}}", escape(biz.name))
                .replace("{{PHONE_HTML}}", phone_html)
                .replace("{{SERVICES}}", services)
                .replace("{{BROWSER_READY}}", "true" if browser_ready else "false"))


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Swagat · the AI receptionist that fills your calendar</title>
<meta name="description" content="Swagat answers every call in English or Hindi, books real appointments, and calls your waitlist when someone cancels.">
<style>
  :root { --bg:#f6f4ef; --card:#fff; --ink:#1c1b19; --ink2:#55524c; --muted:#8a867e; --line:#e8e4dc;
          --accent:#c8561b; --accent-soft:#fbeadf; --ok:#1f7a4d; --ok-soft:#e3f3ea; --radius:18px; }
  * { box-sizing:border-box; }
  html, body { margin:0; }
  body { font:16px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--ink); }
  a { color:var(--accent); }
  .wrap { max-width:1180px; margin:0 auto; padding:0 28px; }
  nav { display:flex; align-items:center; gap:12px; padding:20px 0; }
  .mark { width:34px; height:34px; border-radius:10px; background:var(--accent); color:#fff; display:grid; place-items:center; font-weight:700; }
  nav b { font-size:18px; }
  nav .links { margin-left:auto; display:flex; gap:20px; font-size:14px; }
  nav .links a { color:var(--ink2); text-decoration:none; }
  nav .links a:hover { color:var(--accent); }

  .hero { display:grid; grid-template-columns: 1.05fr 1fr; gap:48px; align-items:center; padding:40px 0 64px; }
  .eyebrow { display:inline-block; font-size:13px; font-weight:600; color:var(--accent); background:var(--accent-soft); padding:4px 12px; border-radius:99px; }
  h1 { font-size:clamp(34px, 4.6vw, 54px); line-height:1.05; letter-spacing:-.03em; margin:16px 0 18px; }
  .lede { font-size:19px; color:var(--ink2); max-width:540px; margin:0 0 28px; }
  .cta { display:flex; align-items:center; gap:18px; flex-wrap:wrap; }
  .talk { display:inline-flex; align-items:center; gap:12px; border:0; cursor:pointer; background:var(--ink); color:#fff;
          font-family:inherit; font-weight:600; font-size:17px; line-height:1; padding:14px 26px 14px 14px; border-radius:99px; box-shadow:0 8px 24px rgba(28,27,25,.18); }
  .talk .mic { width:40px; height:40px; border-radius:50%; background:var(--accent); display:grid; place-items:center; font-size:19px; }
  .talk.live { background:#a23a0c; }
  .talk.live .mic { background:#fff; color:#a23a0c; animation:ring 1.2s infinite; }
  .talk:disabled { opacity:.6; cursor:default; }
  @keyframes ring { 0% { box-shadow:0 0 0 0 rgba(255,255,255,.7); } 100% { box-shadow:0 0 0 14px rgba(255,255,255,0); } }
  .or { color:var(--ink2); font-size:15px; }
  .note { color:var(--muted); font-size:13px; margin-top:14px; }
  .chips { display:flex; flex-wrap:wrap; gap:8px; margin-top:22px; }
  .chip { font-size:13px; padding:6px 12px; border-radius:99px; background:#fff; border:1px solid var(--line); color:var(--ink2); }

  .phone { background:var(--card); border:1px solid var(--line); border-radius:28px; box-shadow:0 20px 60px rgba(28,27,25,.10); overflow:hidden; }
  .phone header { display:flex; align-items:center; gap:10px; padding:16px 20px; border-bottom:1px solid var(--line); }
  .phone header b { font-size:15px; }
  .phone header small { color:var(--muted); display:block; font-size:12px; }
  .state { margin-left:auto; white-space:nowrap; font-size:12px; font-weight:600; padding:3px 10px; border-radius:99px; background:#f1efe9; color:var(--ink2); }
  .state.on { background:var(--ok-soft); color:var(--ok); }
  .chat { height:360px; overflow:auto; padding:18px 20px; display:flex; flex-direction:column; gap:10px; }
  .msg { max-width:85%; padding:9px 13px; border-radius:16px; font-size:15px; line-height:1.4; }
  .msg.agent { background:#f4f1ea; align-self:flex-start; border-bottom-left-radius:5px; }
  .msg.caller { background:var(--ink); color:#fff; align-self:flex-end; border-bottom-right-radius:5px; }
  .placeholder { margin:auto; text-align:center; color:var(--muted); font-size:14px; max-width:280px; }
  .result { border-top:1px solid var(--line); padding:14px 20px; background:#fbfaf7; display:none; }
  .result.show { display:block; }
  .booked { display:flex; gap:12px; align-items:center; }
  .booked .tick { width:34px; height:34px; border-radius:10px; background:var(--ok-soft); display:grid; place-items:center; }
  .booked b { display:block; }
  .booked span { color:var(--ink2); font-size:14px; }
  .controls { display:flex; gap:8px; padding:0 20px 16px; }
  .ghost { border:1px solid var(--line); background:#fff; border-radius:10px; padding:6px 12px; font:inherit; font-size:13px; cursor:pointer; color:var(--ink2); }

  section.band { padding:56px 0; border-top:1px solid var(--line); }
  h2 { font-size:30px; letter-spacing:-.02em; margin:0 0 8px; }
  .sub { color:var(--ink2); margin:0 0 28px; max-width:640px; }
  .cards { display:grid; grid-template-columns:repeat(3, 1fr); gap:18px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:22px; }
  .card .ico { font-size:24px; }
  .card h3 { margin:10px 0 6px; font-size:18px; }
  .card p { margin:0; color:var(--ink2); font-size:15px; }
  .steps { display:grid; grid-template-columns:repeat(4, 1fr); gap:14px; counter-reset:step; }
  .step { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:18px; font-size:15px; color:var(--ink2); }
  .step b { display:block; color:var(--ink); margin-bottom:4px; }
  .step::before { counter-increment:step; content:counter(step); display:inline-grid; place-items:center; width:26px; height:26px; border-radius:50%;
                  background:var(--accent-soft); color:var(--accent); font-weight:700; font-size:13px; margin-bottom:10px; }
  .build { display:grid; grid-template-columns:1fr 1fr; gap:28px; align-items:start; }
  textarea { width:100%; font:inherit; font-size:15px; padding:14px 16px; border:1px solid var(--line); border-radius:14px; background:#fff; resize:vertical; }
  textarea:focus, .talk:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
  button.chip { cursor:pointer; font:inherit; font-size:13px; }
  button.chip:hover { border-color:var(--accent); color:var(--accent); }
  .profile { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:20px; min-height:220px; display:flex; flex-direction:column; }
  .profile h3 { margin:0; font-size:20px; }
  .profile .kind { color:var(--muted); font-size:14px; margin-bottom:12px; }
  .profile table { width:100%; border-collapse:collapse; font-size:14px; margin:6px 0 12px; }
  .profile td { padding:5px 0; border-top:1px solid var(--line); }
  .profile td:last-child { text-align:right; color:var(--ink2); }
  .dashlink { display:inline-block; margin-top:14px; font-size:14px; font-weight:600; }
  .profile .hrs { font-size:13px; color:var(--ink2); margin-bottom:14px; }
  .fill { display:grid; grid-template-columns:1fr 1.05fr; gap:32px; align-items:start; }
  .todo { list-style:none; margin:0 0 20px; padding:0; display:grid; gap:10px; }
  .todo li { display:flex; gap:12px; align-items:flex-start; color:var(--muted); font-size:16px; }
  .todo li .n { flex:none; width:26px; height:26px; border-radius:50%; display:grid; place-items:center; font-size:13px; font-weight:700; background:#ece8df; color:var(--ink2); }
  .todo li.now { color:var(--ink); font-weight:600; } .todo li.now .n { background:var(--accent); color:#fff; }
  .todo li.done { color:var(--ink2); } .todo li.done .n { background:var(--ok-soft); color:var(--ok); }
  .fields { display:flex; gap:10px; flex-wrap:wrap; margin-bottom:16px; }
  .fields label { font-size:13px; color:var(--ink2); display:grid; gap:4px; }
  .fields input, .fields select { font:inherit; font-size:15px; padding:9px 12px; border:1px solid var(--line); border-radius:12px; background:#fff; min-width:170px; }
  .panel { background:var(--card); border:1px solid var(--line); border-radius:22px; overflow:hidden; box-shadow:0 12px 40px rgba(28,27,25,.07); }
  .meter { padding:18px 22px; border-bottom:1px solid var(--line); display:flex; align-items:baseline; gap:12px; flex-wrap:wrap; }
  .meter b { font-size:30px; letter-spacing:-.02em; font-variant-numeric:tabular-nums; }
  .meter span { color:var(--ink2); }
  .meter.lost { background:#fdeeee; } .meter.lost b { color:#a8261c; }
  .meter.won { background:var(--ok-soft); } .meter.won b { color:var(--ok); }
  .slots { padding:10px 22px; }
  .slot { display:flex; gap:14px; align-items:center; padding:10px 12px; margin:6px 0; border-radius:12px; background:#f6f4ef; font-size:15px; }
  .slot time { width:74px; color:var(--ink2); font-variant-numeric:tabular-nums; }
  .slot.empty { background:#fff; outline:2px dashed #d98880; color:#a8261c; }
  .slot.filled { background:var(--ok-soft); outline:2px solid var(--ok); }
  .slot em { margin-left:auto; font-style:normal; font-size:13px; color:var(--ink2); }
  .demochat { padding:6px 22px 18px; display:flex; flex-direction:column; gap:8px; max-height:260px; overflow:auto; }
  .ringing { position:fixed; inset:0; background:rgba(28,27,25,.55); display:none; place-items:center; z-index:20; padding:20px; }
  .ringing.show { display:grid; }
  .ringcard { background:#fff; border-radius:28px; padding:32px 36px; text-align:center; width:min(380px, 100%); }
  .ringcard .mark { width:72px; height:72px; border-radius:50%; font-size:30px; margin:0 auto 16px; animation:pulse 1.2s infinite; }
  @keyframes pulse { 0% { box-shadow:0 0 0 0 rgba(200,86,27,.5); } 100% { box-shadow:0 0 0 24px rgba(200,86,27,0); } }
  @media (prefers-reduced-motion: reduce) { .ringcard .mark, .talk.live .mic { animation:none; } }
  .ringcard h3 { margin:0; font-size:22px; } .ringcard p { margin:6px 0 22px; color:var(--ink2); }
  .ringcard div.row { display:flex; gap:12px; }
  .ringcard button { flex:1; border:0; border-radius:99px; padding:14px; font:inherit; font-weight:600; cursor:pointer; color:#fff; }
  .yes { background:var(--ok); } .no { background:#a8261c; }
  footer { padding:28px 0 48px; color:var(--muted); font-size:14px; border-top:1px solid var(--line); }
  @media (max-width: 900px) { .hero, .build, .fill { grid-template-columns:1fr; gap:32px; } .cards, .steps { grid-template-columns:1fr; } nav .links { display:none; } }
</style>
</head>
<body>
<div class="wrap">
  <nav><div class="mark">S</div><b>Swagat</b>
    <div class="links"><a href="#fill">Watch it fill a slot</a><a href="#yours">Try your business</a><a href="#different">What's different</a><a href="#how">How it works</a><a href="https://github.com/SRAM-07/swagat">GitHub</a></div>
  </nav>

  <div class="hero">
    <div>
      <span class="eyebrow">AI receptionist for Indian small businesses</span>
      <h1>Picks up every call.<br>Fills every cancelled slot.</h1>
      <p class="lede">Swagat answers the phone in English or Hindi and books real appointments. When someone cancels, it <b>calls your waitlist by itself</b> until the slot is filled, and it phones customers the day before so they don't forget.</p>
      <div class="cta">
        <button class="talk" id="talk" type="button"><span class="mic">🎙️</span><span id="talkLabel">Talk to Swagat</span></button>
        <a class="or" href="#fill">Watch it fill a slot ↓</a>
        <span class="or">{{PHONE_HTML}}</span>
      </div>
      <div class="note" id="note">Uses your microphone. Free, up to 5 minutes. {{BUSINESS}} is a demo salon, so book anything you like.</div>
      <div class="chips">
        <span class="chip">“I want a haircut tomorrow evening”</span>
        <span class="chip">“मुझे कल facial book करना है”</span>
        <span class="chip">“Is there parking?”</span>
        <span class="chip">“Can I move it to Sunday?”</span>
      </div>
    </div>

    <div class="phone" aria-live="polite">
      <header><div class="mark" style="width:30px;height:30px;font-size:14px">S</div>
        <div><b>{{BUSINESS}}</b><small>{{SERVICES}}</small></div>
        <span class="state" id="state">Ready</span></header>
      <div class="chat" id="chat"><div class="placeholder">Press <b>Talk to Swagat</b> and say hello. The conversation appears here as you speak.</div></div>
      <div class="controls" id="controls" style="display:none">
        <button class="ghost" id="mute" type="button">Mute</button>
        <button class="ghost" id="hang" type="button">Hang up</button>
      </div>
      <div class="result" id="result"></div>
    </div>
  </div>
</div>

<section class="band" id="fill"><div class="wrap">
  <h2>Watch it fill a cancelled slot. You're the next customer.</h2>
  <p class="sub">A salon's evening is full and you're on the waitlist. Cancel someone's booking and see what happens. Swagat will ring this page, so keep your sound on.</p>
  <div class="fill">
    <div>
      <ol class="todo" id="todo">
        <li class="now"><span class="n">1</span><span>Join the waitlist</span></li>
        <li><span class="n">2</span><span>Someone cancels their booking</span></li>
        <li><span class="n">3</span><span>Swagat rings you by itself. Answer it</span></li>
        <li><span class="n">4</span><span>Say yes, and the slot is yours</span></li>
      </ol>
      <div class="fields" id="fillFields">
        <label>Your first name<input id="fillName" maxlength="30" autocomplete="given-name" placeholder="e.g. Priya"></label>
        <label>Swagat should speak<select id="fillLang"><option value="english">English</option><option value="hindi">हिंदी (Hindi)</option></select></label>
      </div>
      <button class="talk" id="fillBtn" type="button"><span class="mic">⏳</span><span id="fillLabel">Join the waitlist</span></button>
      <div class="note" id="fillNote" role="status">Uses your microphone when you answer. Nothing is charged and nobody else is called.</div>
    </div>
    <div class="panel" aria-live="polite">
      <div class="meter" id="meter"><b>Tomorrow evening</b><span>Join the waitlist to see the evening's bookings.</span></div>
      <div class="slots" id="slots"></div>
      <div class="demochat" id="demoChat"></div>
    </div>
  </div>
</div></section>

<div class="ringing" id="ringing" role="alertdialog" aria-labelledby="ringTitle"><div class="ringcard">
  <div class="mark">S</div><h3 id="ringTitle">Swagat is calling you</h3><p id="ringText">A slot just opened.</p>
  <div class="row"><button class="no" id="ringNo" type="button">Decline</button><button class="yes" id="ringYes" type="button">Answer</button></div>
</div></div>

<section class="band" id="yours"><div class="wrap">
  <h2>Try it with your own business</h2>
  <p class="sub">Describe any small business in a sentence or two. Swagat sets up a receptionist for it in seconds, and you can talk to it right away.</p>
  <div class="build">
    <div>
      <textarea id="desc" rows="4" maxlength="1200" placeholder="e.g. Smile Dental, Koramangala. Cleaning ₹800 (30 min), filling ₹1500 (45 min), root canal ₹6000 (90 min). Open 9 to 6, closed Sunday. Two dentists."></textarea>
      <div class="chips" style="margin-top:10px">
        <button class="chip ex" type="button" data-ex="Smile Dental, Koramangala, Bengaluru. Cleaning ₹800 for 30 minutes, filling ₹1500 for 45 minutes, root canal ₹6000 for 90 minutes. Open 9am to 6pm, closed Sunday. Two dentists.">🦷 Dental clinic</button>
        <button class="chip ex" type="button" data-ex="FitZone gym, HSR Layout. Personal training session ₹700 for 60 minutes, trial class free for 45 minutes, diet consultation ₹500 for 30 minutes. Open 6am to 10pm every day.">🏋️ Gym</button>
        <button class="chip ex" type="button" data-ex="Bright Minds tuition centre, Jayanagar. Maths class ₹400 per hour, science class ₹400 per hour, demo class free 30 minutes. Open 4pm to 8pm weekdays and 9am to 1pm Saturday, closed Sunday.">📚 Tuition centre</button>
      </div>
      <button class="talk" id="build" type="button" style="margin-top:16px"><span class="mic">✨</span><span id="buildLabel">Create my receptionist</span></button>
      <div class="note" id="buildNote"></div>
    </div>
    <div class="profile" id="profile"><div class="placeholder">Your receptionist's setup appears here: services, prices and opening hours, ready to take calls.</div></div>
  </div>
</div></section>

<section class="band" id="different"><div class="wrap">
  <h2>Most AI receptionists wait for the phone to ring. Swagat picks it up itself.</h2>
  <p class="sub">A missed call or an empty chair is lost money for a small shop. Swagat answers every call and also works on its own to keep the calendar full.</p>
  <div class="cards">
    <div class="card"><div class="ico">📞</div><h3>Fills cancelled slots</h3><p>When a slot frees up, Swagat phones the waitlist one by one: “a 6 PM slot just opened, want it?” The first yes gets it, with an SMS confirmation.</p></div>
    <div class="card"><div class="ico">🔔</div><h3>Prevents no-shows</h3><p>The evening before, Swagat calls tomorrow's customers. They confirm, move or cancel by voice, and any cancellation goes straight to the waitlist.</p></div>
    <div class="card"><div class="ico">🗣️</div><h3>English, Hindi, Hinglish</h3><p>Callers switch language mid-sentence and Swagat follows, in one natural voice. It reads bookings back before confirming and never invents details.</p></div>
  </div>
</div></section>

<section class="band" id="how"><div class="wrap">
  <h2>How it works</h2>
  <p class="sub">Built on Twilio ConversationRelay and Google Gemini. Open source under the MIT licence.</p>
  <div class="steps">
    <div class="step"><b>The call arrives</b>Twilio turns speech into text and streams it to Swagat.</div>
    <div class="step"><b>Gemini decides</b>It replies in the caller's language and calls tools for anything real.</div>
    <div class="step"><b>Code checks everything</b>Hours, free chairs and confirmations are checked in code, not left to the AI.</div>
    <div class="step"><b>The owner sees it live</b>Bookings, waitlist calls and transcripts appear on the dashboard at once.</div>
  </div>
</div></section>

<footer><div class="wrap">Swagat, built for the Twilio Voice AI Hackathon · <a href="https://github.com/SRAM-07/swagat">Source code</a></div></footer>

<script src="/static/twilio-voice.min.js"></script>
<script>
const BROWSER_READY = {{BROWSER_READY}};
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let device = null, call = null, identity = null, poll = null, muted = false, lastKey = "", currentBiz = null, waiting = false, fill = null;
const DEFAULT_HEADER = document.querySelector(".phone header").innerHTML;

function setState(text, on) { $("state").textContent = text; $("state").className = "state" + (on ? " on" : ""); }
function setButton(live, label, disabled) {
  $("talk").className = "talk" + (live ? " live" : ""); $("talkLabel").textContent = label; $("talk").disabled = !!disabled;
}

async function refreshSession() {
  if (!identity) return;
  try {
    const r = await fetch("/api/session/" + identity + (currentBiz ? "?biz=" + currentBiz : ""));
    if (!r.ok) return;
    const d = await r.json();
    const c = d.calls[0];
    const key = JSON.stringify([c && c.transcript.length, d.bookings, d.waitlist]);
    if (key === lastKey) return;
    lastKey = key;
    if (c && c.transcript.length) {
      $("chat").innerHTML = c.transcript.map(t => `<div class="msg ${t.role === "caller" ? "caller" : "agent"}">${esc(t.text)}</div>`).join("");
      $("chat").scrollTop = $("chat").scrollHeight;
    }
    waiting = d.waitlist.some(w => w.status === "waiting");
    const live = d.bookings.filter(b => b.status === "booked");
    let html = "";
    live.forEach(b => {
      const when = new Date(b.start).toLocaleString("en-IN", {weekday:"short", day:"numeric", month:"short", hour:"numeric", minute:"2-digit"});
      html += `<div class="booked"><div class="tick">✅</div><div><b>Booked: ${esc(b.service)}</b><span>${esc(when)} · for ${esc(b.customer_name)} · ref #${esc(b.ref)}</span></div></div>`;
    });
    d.waitlist.filter(w => w.status === "waiting").forEach(w => {
      html += `<div class="booked"><div class="tick">⏳</div><div><b>On the waitlist: ${esc(w.service)}</b><span>Swagat will call back if a slot opens on ${esc(w.day)}</span></div></div>`;
    });
    $("result").innerHTML = html; $("result").className = "result" + (html ? " show" : "");
  } catch (e) {}
}

function closeDevice() { if (device) { try { device.destroy(); } catch (e) {} device = null; } hideRing(); }
function openDevice(token, ringText) {
  closeDevice();
  device = new Twilio.Device(token, {codecPreferences: ["opus", "pcmu"], logLevel: "error"});
  device.on("incoming", c => showRing(c, ringText));
  device.on("error", e => console.warn("Twilio device", e));
}

// Swagat is ringing this page (a waitlisted slot opened).
let ringing = null;
function hideRing() { ringing = null; $("ringing").className = "ringing"; }
function showRing(c, text) {
  ringing = c; $("ringText").textContent = text; $("ringing").className = "ringing show"; $("ringYes").focus();
  c.on("cancel", hideRing); c.on("disconnect", hideRing); c.on("reject", hideRing);
}
$("ringNo").addEventListener("click", () => { const c = ringing; hideRing(); if (c) c.reject(); });
$("ringYes").addEventListener("click", () => {
  const c = ringing; if (!c) return;
  $("ringing").className = "ringing"; call = c; ringing = null;
  if (fill) { c.on("disconnect", () => { call = null; drawFill(); }); c.on("error", () => { call = null; drawFill(); }); }
  else {
    c.on("disconnect", ended); c.on("error", ended);
    setState("On the line", true); setButton(true, "Hang up"); $("controls").style.display = "flex";
    clearInterval(poll); poll = setInterval(refreshSession, 1500);
  }
  c.accept();
  if (fill) drawFill();
});

async function start(bizId) {
  if (fill) endFill();
  currentBiz = bizId || null;
  if (!currentBiz) document.querySelector(".phone header").innerHTML = DEFAULT_HEADER;
  if (!BROWSER_READY || !window.Twilio) { $("note").textContent = "Browser calling isn't available right now. Please use the phone number."; return; }
  setButton(false, "Connecting…", true); setState("Connecting", false);
  try {
    const r = await fetch("/api/browser-token", {method: "POST"});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "Could not start the call.");
    identity = d.identity; lastKey = "";
    openDevice(d.token, "You asked for the waitlist, and a slot just opened.");
    call = await device.connect(currentBiz ? {params: {biz: currentBiz}} : {});
    device.register().catch(() => {});  // so the waitlist can ring this page later
    call.on("accept", () => { setState("On the line", true); setButton(true, "Hang up"); $("controls").style.display = "flex";
                              $("chat").innerHTML = '<div class="placeholder">Swagat is saying hello…</div>'; });
    call.on("disconnect", ended); call.on("cancel", ended); call.on("reject", ended);
    call.on("error", e => { $("note").textContent = "Call problem: " + (e.message || e); ended(); });
    clearInterval(poll); poll = setInterval(refreshSession, 1500);
  } catch (e) {
    $("note").textContent = (e && e.message && e.message.includes("Permission")) ? "Please allow microphone access and try again." : (e.message || String(e));
    ended();
  }
}

function ended() {
  setState("Call ended", false); setButton(false, "Talk again"); $("controls").style.display = "none";
  call = null; muted = false; $("mute").textContent = "Mute";
  const mine = device;
  setTimeout(async () => {
    await refreshSession(); clearInterval(poll);
    if (device !== mine || call || ringing) return;      // something new already started
    if (waiting) $("note").textContent = "You're on the waitlist. Keep this page open and Swagat will ring you here if the slot opens.";
    else closeDevice();
  }, 2500);
}

$("talk").addEventListener("click", () => { if (call) { call.disconnect(); } else { start(); } });

// --- Watch it fill a slot --------------------------------------------------------------
const FILL_NOTE = $("fillNote").textContent;
const clock = iso => new Date(iso).toLocaleTimeString("en-IN", {hour:"numeric", minute:"2-digit"});
const inr = n => "₹" + Number(n).toLocaleString("en-IN");
function fillStep(n) { [...$("todo").children].forEach((li, i) => li.className = i < n ? "done" : i === n ? "now" : ""); }
function fillButton(label, icon, disabled) { $("fillLabel").textContent = label; $("fillBtn").querySelector(".mic").textContent = icon; $("fillBtn").disabled = !!disabled; }
function endFill() { if (fill) { clearInterval(fill.poll); clearInterval(fill.tick); } fill = null; }

function drawFill() {
  if (!fill) return;
  const d = fill.data, s = d.status, seconds = Math.max(0, Math.round((Date.now() - fill.zero) / 1000));
  const meter = $("meter"), took = d.seconds.accepted != null ? Math.round(d.seconds.accepted) : null;
  const over = ["declined", "no_answer", "no_decision", "failed", "taken"].includes(s);
  if (s === "ready") { meter.className = "meter"; meter.innerHTML = `<b>Fully booked</b><span>${esc(d.visitor)}, you're next on the waitlist for a ${esc(d.service.toLowerCase())}.</span>`; }
  else if (s === "accepted") { meter.className = "meter won"; meter.innerHTML = `<b>${inr(d.price)} recovered in ${took}s</b><span>Nobody at the shop touched a phone.</span>`; }
  else { meter.className = "meter lost"; meter.innerHTML = `<b>${inr(d.price)} empty</b><span>${over ? "The slot is still open." : `for ${seconds}s. Swagat is on it…`}</span>`; }
  $("slots").innerHTML = d.rows.filter(r => r.status === "booked" || (r.slot && s !== "accepted")).map(r => r.status !== "booked"
    ? `<div class="slot empty"><time>${clock(r.time)}</time><b>Empty</b><em>${esc(r.name)} cancelled</em></div>`
    : `<div class="slot ${r.refilled ? "filled" : ""}"><time>${clock(r.time)}</time><b>${esc(r.name)}</b><em>${r.refilled ? "from the waitlist · #" + esc(d.ref) : esc(d.service)}</em></div>`).join("");
  const chat = $("demoChat"), html = d.transcript.map(t => `<div class="msg ${t.role === "caller" ? "caller" : "agent"}">${esc(t.text)}</div>`).join("");
  if (chat.dataset.n !== String(d.transcript.length)) { chat.innerHTML = html; chat.dataset.n = d.transcript.length; chat.scrollTop = chat.scrollHeight; }

  if (s === "ready") { fillStep(1); fillButton(`Cancel ${d.booked_by}'s ${clock(d.start)} booking`, "✖"); }
  else if (s === "accepted") { fillStep(4); fillButton(call ? "On the line…" : "Try it again", "↻", !!call); $("fillNote").textContent = `Freed, offered by phone and booked again in ${took} seconds.`; }
  else if (over && !call) { fillStep(2); fillButton("Try it again", "↻");
    $("fillNote").textContent = s === "declined" ? "You said no, so Swagat would now ring the next person on the waitlist."
      : s === "failed" ? "The call couldn't be placed. Please try again."
      : "That call ended without a yes, so Swagat would now ring the next person on the waitlist."; }
  else { const on = d.seconds.answered != null; fillStep(on ? 3 : 2);
    fillButton(on ? "On the line…" : "Swagat is calling you…", "📞", true);
    $("fillNote").textContent = on ? "Say “yes”, or ask for a different time." : "Your browser is about to ring. You didn't press anything: Swagat noticed the free slot and picked up the phone."; }
}

async function pollFill() {
  const f = fill; if (!f) return;
  try {
    const r = await fetch("/api/demo/" + f.id); if (!r.ok || fill !== f) return;
    f.data = await r.json(); if (f.data.seconds.cancelled != null) f.zero = Date.now() - f.data.elapsed * 1000;
    drawFill();
    const over = ["accepted", "declined", "no_answer", "no_decision", "failed", "taken"].includes(f.data.status);
    if (over && !call) { clearInterval(f.poll); clearInterval(f.tick); setTimeout(() => { if (fill === f && !call) closeDevice(); }, 1000); }
  } catch (e) {}
}

async function joinFill() {
  if (call) { $("fillNote").textContent = "Please finish the call you're on first."; return; }
  if (!BROWSER_READY || !window.Twilio) { $("fillNote").textContent = "Browser calling isn't available right now. Please use the phone number above."; return; }
  endFill(); fillStep(0); fillButton("Joining…", "⏳", true); $("fillNote").textContent = FILL_NOTE;
  try {
    const mic = await navigator.mediaDevices.getUserMedia({audio: true}); mic.getTracks().forEach(t => t.stop());
    const r = await fetch("/api/demo", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name: $("fillName").value, language: $("fillLang").value})});
    const d = await r.json(); if (!r.ok) throw new Error(d.detail || "Could not start the demo.");
    openDevice(d.token, `${d.booked_by}'s ${clock(d.start)} slot just opened.`);
    await device.register();  // only cancel once we can really be rung
    fill = {id: d.id, data: d, zero: Date.now()}; $("demoChat").innerHTML = ""; $("demoChat").dataset.n = ""; drawFill();
  } catch (e) {
    closeDevice(); fillButton("Join the waitlist", "⏳");
    $("fillNote").textContent = e && (e.name === "NotAllowedError" || e.name === "NotFoundError") ? "Please allow microphone access, so you can answer when Swagat rings." : (e.message || String(e));
  }
}

$("fillBtn").addEventListener("click", async () => {
  if (!fill || fill.data.status !== "ready") return joinFill();
  const f = fill; fillButton("Cancelling…", "✖", true);
  const r = await fetch("/api/demo/" + f.id + "/cancel", {method: "POST"}); const d = await r.json();
  if (!r.ok) { $("fillNote").textContent = d.detail || "Please try again."; endFill(); fillButton("Join the waitlist", "⏳"); return; }
  f.data = d; f.zero = Date.now(); drawFill();
  f.poll = setInterval(pollFill, 1000); f.tick = setInterval(drawFill, 500);
});
if (!BROWSER_READY) { fillButton("Join the waitlist", "⏳", true); $("fillNote").textContent = "Browser calling isn't available right now."; }

const fmtHours = h => {
  const days = ["monday","tuesday","wednesday","thursday","friday","saturday","sunday"], short = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"];
  const groups = []; days.forEach((d, i) => { const v = h[d]; const g = groups[groups.length - 1];
    if (g && g.v === v) g.end = i; else groups.push({v, start: i, end: i}); });
  return groups.map(g => `${short[g.start]}${g.end > g.start ? "–" + short[g.end] : ""} ${g.v === "closed" ? "closed" : g.v.replace("-", "–")}`).join(" · ");
};

document.querySelectorAll(".ex").forEach(b => b.addEventListener("click", () => { $("desc").value = b.dataset.ex; $("desc").focus(); }));
$("build").addEventListener("click", async () => {
  const text = $("desc").value.trim();
  if (text.length < 10) { $("buildNote").textContent = "Describe the business first: name, services with prices, and opening hours."; return; }
  $("build").disabled = true; $("buildLabel").textContent = "Setting it up…"; $("buildNote").textContent = "";
  try {
    const r = await fetch("/api/businesses", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({description: text})});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "Couldn't create it.");
    const p = d.profile;
    $("profile").innerHTML = `<h3>${esc(p.name)}</h3><div class="kind">${esc(p.type)}${p.address ? " · " + esc(p.address) : ""}</div>
      <table>${p.services.map(s => `<tr><td>${esc(s.name)}</td><td>${s.minutes} min · ₹${Number(s.price).toLocaleString("en-IN")}</td></tr>`).join("")}</table>
      <div class="hrs">🕘 ${esc(fmtHours(p.hours))}</div>
      <button class="talk" id="talkMine" type="button"><span class="mic">🎙️</span><span>Talk to ${esc(p.name)}</span></button>
      <a class="dashlink" href="/dashboard?biz=${encodeURIComponent(d.id)}" target="_blank" rel="noopener">Open ${esc(p.name)}'s owner dashboard ↗</a>
      <div class="note">Your receptionist has its own private calendar. Keep this link to see its bookings and calls.</div>`;
    let bizId = d.id;
    $("talkMine").addEventListener("click", async () => {
      if (call) return;
      // The server may have restarted since this card was made: rebuild the receptionist if it's gone.
      const check = await fetch("/api/businesses/" + bizId);
      if (check.status === 404) {
        $("buildNote").textContent = "That receptionist had expired, so I'm setting it up again…";
        const again = await fetch("/api/businesses", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({description: text})});
        const fresh = await again.json();
        if (!again.ok) { $("buildNote").textContent = fresh.detail || "Couldn't set it up again. Please press Create my receptionist."; return; }
        bizId = fresh.id; $("buildNote").textContent = "";
        const link = document.querySelector("#profile .dashlink"); if (link) link.href = "/dashboard?biz=" + encodeURIComponent(bizId);
      }
      document.querySelector(".phone header").innerHTML = `<div class="mark" style="width:30px;height:30px;font-size:14px">${esc(p.name[0] || "S")}</div>
        <div><b>${esc(p.name)}</b><small>${esc(p.services.slice(0, 3).map(s => s.name + " ₹" + s.price).join(" · "))}</small></div><span class="state" id="state">Ready</span>`;
      $("chat").innerHTML = '<div class="placeholder">Connecting to your receptionist…</div>'; $("result").className = "result";
      window.scrollTo({top: 0, behavior: "smooth"});
      start(bizId);
    });
  } catch (e) { $("buildNote").textContent = e.message || String(e); }
  $("build").disabled = false; $("buildLabel").textContent = "Create my receptionist";
});
$("hang").addEventListener("click", () => call && call.disconnect());
$("mute").addEventListener("click", () => { if (!call) return; muted = !muted; call.mute(muted); $("mute").textContent = muted ? "Unmute" : "Mute"; });
if (!BROWSER_READY) { setButton(false, "Talk to Swagat", true); $("note").textContent = "Browser calling isn't available right now. Please use the phone number."; }
</script>
</body>
</html>
"""
