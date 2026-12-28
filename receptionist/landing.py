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
  footer { padding:28px 0 48px; color:var(--muted); font-size:14px; border-top:1px solid var(--line); }
  @media (max-width: 900px) { .hero, .build { grid-template-columns:1fr; gap:32px; } .cards, .steps { grid-template-columns:1fr; } nav .links { display:none; } }
</style>
</head>
<body>
<div class="wrap">
  <nav><div class="mark">S</div><b>Swagat</b>
    <div class="links"><a href="#yours">Try your business</a><a href="#different">What's different</a><a href="#how">How it works</a><a href="https://github.com/SRAM-07/swagat">GitHub</a></div>
  </nav>

  <div class="hero">
    <div>
      <span class="eyebrow">AI receptionist for Indian small businesses</span>
      <h1>Picks up every call.<br>Fills every cancelled slot.</h1>
      <p class="lede">Swagat answers the phone in English or Hindi and books real appointments. When someone cancels, it <b>calls your waitlist by itself</b> until the slot is filled, and it phones customers the day before so they don't forget.</p>
      <div class="cta">
        <button class="talk" id="talk" type="button"><span class="mic">🎙️</span><span id="talkLabel">Talk to Swagat</span></button>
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
let device = null, call = null, identity = null, poll = null, muted = false, lastKey = "", currentBiz = null;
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

async function start(bizId) {
  currentBiz = bizId || null;
  if (!currentBiz) document.querySelector(".phone header").innerHTML = DEFAULT_HEADER;
  if (!BROWSER_READY || !window.Twilio) { $("note").textContent = "Browser calling isn't available right now. Please use the phone number."; return; }
  setButton(false, "Connecting…", true); setState("Connecting", false);
  try {
    const r = await fetch("/api/browser-token", {method: "POST"});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "Could not start the call.");
    identity = d.identity; lastKey = "";
    device = new Twilio.Device(d.token, {codecPreferences: ["opus", "pcmu"], logLevel: "error"});
    call = await device.connect(currentBiz ? {params: {biz: currentBiz}} : {});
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
  if (device) { try { device.destroy(); } catch (e) {} device = null; }
  call = null; muted = false; $("mute").textContent = "Mute";
  setTimeout(() => { refreshSession(); clearInterval(poll); }, 2500);
}

$("talk").addEventListener("click", () => { if (call) { call.disconnect(); } else { start(); } });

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
