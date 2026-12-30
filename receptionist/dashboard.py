"""The owner's live dashboard: today's numbers, the day's schedule, the live call, the waitlist
and messages. Refreshes every two seconds from /api/state."""

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{BUSINESS}} · Swagat</title>
<style>
  :root {
    --bg:#f6f4ef; --card:#ffffff; --ink:#1c1b19; --ink2:#55524c; --muted:#8a867e; --line:#e8e4dc;
    --accent:#c8561b; --accent-soft:#fbeadf; --ok:#1f7a4d; --ok-soft:#e3f3ea; --warn:#9a6a00; --warn-soft:#fdf3d7;
    --blue:#2457a6; --blue-soft:#e6eefb; --radius:14px;
  }
  * { box-sizing:border-box; }
  html, body { margin:0; }
  body { font:14px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--ink); }
  button, input { font:inherit; }

  .top { display:flex; align-items:center; gap:14px; padding:14px 28px; background:var(--card); border-bottom:1px solid var(--line); position:sticky; top:0; z-index:5; }
  .brand { display:flex; align-items:center; gap:10px; }
  .mark { width:32px; height:32px; border-radius:9px; background:var(--accent); color:#fff; display:grid; place-items:center; font-weight:700; font-size:16px; }
  .brand b { font-size:16px; letter-spacing:-.01em; }
  .brand span { color:var(--muted); font-size:13px; display:block; margin-top:-2px; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:3px 10px; border-radius:99px; font-size:12px; font-weight:600; background:var(--ok-soft); color:var(--ok); }
  .pill.off { background:#f1efe9; color:var(--muted); }
  .dot { width:7px; height:7px; border-radius:50%; background:currentColor; }
  .pill.live .dot { animation:pulse 1.4s infinite; }
  @keyframes pulse { 50% { opacity:.25; } }
  .callme { margin-left:auto; display:flex; gap:8px; align-items:center; }
  .callme input { padding:8px 12px; border:1px solid var(--line); border-radius:10px; width:180px; background:#fbfaf7; }
  .btn { padding:8px 14px; border:0; border-radius:10px; background:var(--accent); color:#fff; font-weight:600; cursor:pointer; }
  .btn:disabled { opacity:.55; cursor:default; }
  .btn.ghost { background:#fff; color:var(--ink2); border:1px solid var(--line); font-weight:500; padding:3px 10px; font-size:12px; }
  .btn.ghost:hover { border-color:var(--accent); color:var(--accent); }
  #callmsg { font-size:12px; color:var(--muted); max-width:240px; }

  main { padding:22px 28px 40px; max-width:1360px; margin:0 auto; display:grid; gap:18px; }

  .kpis { display:grid; grid-template-columns:repeat(5, 1fr); gap:14px; }
  .kpi { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:14px 16px; }
  .kpi .label { color:var(--muted); font-size:12px; font-weight:600; text-transform:uppercase; letter-spacing:.04em; }
  .kpi .value { font-size:26px; font-weight:700; letter-spacing:-.02em; margin-top:4px; font-variant-numeric:tabular-nums; }
  .kpi .sub { color:var(--ink2); font-size:12px; margin-top:2px; }
  .kpi.hero { background:var(--ink); color:#fff; border-color:var(--ink); }
  .kpi.hero .label { color:#c9c4b8; } .kpi.hero .sub { color:#e7e2d6; }

  .grid { display:grid; grid-template-columns: minmax(0, 1.55fr) minmax(0, 1fr); gap:18px; align-items:start; }
  .col { display:grid; gap:18px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); overflow:hidden; }
  .card > header { display:flex; align-items:center; gap:10px; padding:14px 18px; border-bottom:1px solid var(--line); }
  .card > header h2 { margin:0; font-size:14px; font-weight:650; }
  .card > header .hint { color:var(--muted); font-size:12px; margin-left:auto; }
  .body { padding:14px 18px; }
  .empty { color:var(--muted); padding:18px; text-align:center; }

  .tabs { display:flex; gap:6px; margin-left:auto; flex-wrap:wrap; }
  .tab { border:1px solid var(--line); background:#fbfaf7; border-radius:8px; padding:4px 10px; font-size:12px; cursor:pointer; color:var(--ink2); }
  .tab.on { background:var(--ink); color:#fff; border-color:var(--ink); }
  .sched { position:relative; margin:10px 0 4px 54px; }
  .hour { position:absolute; left:-54px; right:0; border-top:1px dashed var(--line); font-size:11px; color:var(--muted); }
  .hour span { position:relative; top:-8px; background:var(--card); padding-right:6px; }
  .nowline { position:absolute; left:-6px; right:0; border-top:2px solid var(--accent); z-index:2; }
  .nowline::before { content:""; position:absolute; left:-4px; top:-5px; width:8px; height:8px; border-radius:50%; background:var(--accent); }
  .appt { position:absolute; border-radius:10px; padding:6px 10px; font-size:12px; overflow:hidden; border:1px solid; display:flex; gap:10px; align-items:flex-start; z-index:1; }
  .appt b { font-size:13px; }
  .appt .meta { color:var(--ink2); }
  .appt.booked { background:var(--blue-soft); border-color:#c9d8f2; }
  .appt.rescued { background:var(--ok-soft); border-color:#bfe3cf; }
  .appt.cancelled { background:repeating-linear-gradient(135deg,#faf9f6,#faf9f6 6px,#f2f0eb 6px,#f2f0eb 12px); border-color:var(--line); color:var(--muted); }
  .appt.cancelled b { text-decoration:line-through; }
  .appt .act { margin-left:auto; flex:none; }
  .appt.compact { padding:2px 8px; align-items:center; }
  .appt.compact .txt { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0; }
  .appt.compact .act .btn { padding:1px 8px; }
  .appt .act { display:flex; gap:6px; }
  .badge { display:inline-block; font-size:11px; font-weight:600; padding:1px 8px; border-radius:99px; background:#f1efe9; color:var(--ink2); }
  .badge.ok { background:var(--ok-soft); color:var(--ok); } .badge.warn { background:var(--warn-soft); color:var(--warn); }
  .badge.hi { background:var(--accent-soft); color:var(--accent); }
  .closed { padding:40px; text-align:center; color:var(--muted); }

  .chat { display:flex; flex-direction:column; gap:8px; max-height:420px; overflow:auto; padding:14px 18px; }
  .msg { max-width:86%; padding:8px 12px; border-radius:14px; line-height:1.4; }
  .msg.agent { background:#f4f1ea; align-self:flex-start; border-bottom-left-radius:4px; }
  .msg.caller { background:var(--ink); color:#fff; align-self:flex-end; border-bottom-right-radius:4px; }
  .msg small { display:block; font-size:10px; opacity:.6; margin-top:2px; }
  .callhead { display:flex; align-items:center; gap:8px; flex-wrap:wrap; width:100%; }
  .typing { align-self:flex-start; color:var(--muted); font-size:12px; }
  .msg.owner { align-self:center; background:var(--warn-soft); color:var(--warn); font-size:12px; border-radius:10px; max-width:92%; }
  .ownerctl { display:flex; gap:8px; padding:10px 18px 14px; border-top:1px solid var(--line); background:#fbfaf7; }
  .ownerctl input { flex:1; min-width:0; padding:8px 12px; border:1px solid var(--line); border-radius:10px; }
  .ownerctl .btn.ghost { font-size:13px; padding:6px 12px; }

  .row { display:flex; gap:12px; align-items:flex-start; padding:10px 0; border-top:1px solid var(--line); }
  .row:first-child { border-top:0; }
  .row .grow { flex:1; min-width:0; }
  .when { color:var(--muted); font-size:12px; white-space:nowrap; }
  .ico { width:28px; height:28px; border-radius:8px; display:grid; place-items:center; font-size:14px; flex:none; background:#f4f1ea; }
  .ico.ok { background:var(--ok-soft); } .ico.call { background:var(--warn-soft); } .ico.msg { background:var(--blue-soft); }
  .new { animation: flash 2.4s ease-out; }
  @keyframes flash { from { background:var(--accent-soft); } to { background:transparent; } }
  .appt.new { animation: pop 2.4s ease-out; }
  @keyframes pop { from { box-shadow:0 0 0 4px var(--accent); } to { box-shadow:0 0 0 0 transparent; } }
  .older > summary { cursor:pointer; color:var(--ink2); font-size:12px; padding:10px 18px; border-top:1px solid var(--line); }
  .older > .body { padding-top:0; }
  .oc { border-top:1px solid var(--line); }
  .oc:first-child { border-top:0; }
  .oc summary { display:flex; align-items:center; gap:8px; padding:10px 0; cursor:pointer; list-style:none; }
  .oc summary::-webkit-details-marker { display:none; }
  .oc .chev { color:var(--muted); transition:transform .15s; }
  .oc[open] .chev { transform:rotate(90deg); }
  .oc .grow { flex:1; min-width:0; }
  .ocbody { display:flex; flex-direction:column; gap:8px; padding:2px 0 14px; }

  @media (max-width: 1100px) { .kpis { grid-template-columns:repeat(2, 1fr); } .grid { grid-template-columns:1fr; } }
  @media (max-width: 640px) { .top { flex-wrap:wrap; padding:12px 16px; } .callme { margin-left:0; width:100%; flex-wrap:wrap; } .callme input { flex:1; } main { padding:16px; } }
</style>
</head>
<body>
<div class="top">
  <div class="brand"><div class="mark">S</div><div><b>{{BUSINESS}}</b><span>Swagat AI receptionist</span></div></div>
  <span class="pill" id="status"><span class="dot"></span>Online</span>
  <a id="practice" href="/selftest" style="color:inherit;font-size:14px">Practice calls</a>
  <form id="callme" class="callme">
    <input id="callto" type="tel" value="{{OWNER_PHONE}}" placeholder="+919876543210" aria-label="Phone number to call">
    <button class="btn" type="submit">📞 Call me</button>
    <span id="callmsg"></span>
  </form>
</div>

<main>
  <section class="kpis">
    <div class="kpi hero"><div class="label">Booked by Swagat today</div><div class="value" id="k-rev">₹0</div><div class="sub" id="k-rev-sub">0 bookings</div></div>
    <div class="kpi"><div class="label">Calls answered</div><div class="value" id="k-calls">0</div><div class="sub" id="k-calls-sub">today</div></div>
    <div class="kpi"><div class="label">Rescued by waitlist</div><div class="value" id="k-rescued">₹0</div><div class="sub" id="k-rescued-sub">cancelled slots refilled</div></div>
    <div class="kpi"><div class="label">On the waitlist</div><div class="value" id="k-wait">0</div><div class="sub">called back automatically</div></div>
    <div class="kpi"><div class="label">English / Hindi</div><div class="value" id="k-lang">–</div><div class="sub">calls by language</div></div>
  </section>

  <div class="grid">
    <div class="col">
      <section class="card">
        <header><h2>Schedule</h2><div class="tabs" id="tabs"></div></header>
        <div class="body" id="schedule"><div class="empty">Loading…</div></div>
      </section>
      <section class="card">
        <header><h2>Waitlist auto-fill</h2><span class="hint">Swagat phones these customers when a slot frees up</span></header>
        <div class="body" id="waitlist"></div>
      </section>
    </div>
    <div class="col">
      <section class="card">
        <header><div class="callhead" id="callhead"><h2>Live call</h2></div></header>
        <div class="chat" id="chat"><div class="empty">No calls yet. Press “Call me” to try Swagat.</div></div>
        <form class="ownerctl" id="ownerctl" style="display:none">
          <input id="whisper" maxlength="300" placeholder="Whisper to Swagat, e.g. “offer 10% off today”" aria-label="Whisper an instruction to Swagat">
          <button class="btn ghost" type="submit">Whisper</button>
          <button class="btn" type="button" id="takeover" title="Connect the caller to your phone now">Take over</button>
        </form>
        <details class="older" id="older" style="display:none"><summary>Earlier calls</summary><div class="body" id="oldcalls"></div></details>
      </section>
      <section class="card">
        <header><h2>Activity</h2></header>
        <div class="body" id="activity"><div class="empty">Nothing yet.</div></div>
      </section>
      <section class="card">
        <header><h2>Messages for you</h2></header>
        <div class="body" id="messages"><div class="empty">No messages.</div></div>
      </section>
    </div>
  </div>
</main>

<script>
const params = new URLSearchParams(location.search);
const token = params.get("token") || "", bizId = params.get("biz") || "";
if (token) document.getElementById("practice").href = "/selftest?token=" + encodeURIComponent(token);
const SANDBOX = {{SANDBOX}};
const qs = () => bizId ? "biz=" + encodeURIComponent(bizId) : "token=" + encodeURIComponent(token);
const q = s => document.getElementById(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const rupees = n => "₹" + Number(n || 0).toLocaleString("en-IN");
const dt = iso => new Date(iso.length === 10 ? iso + "T00:00" : iso);
const time = iso => dt(iso).toLocaleTimeString("en-IN", {hour:"numeric", minute:"2-digit"});
const addDays = (ymd, n) => { const d = dt(ymd); d.setDate(d.getDate() + n);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const dayLabel = (iso, today) => { const d = iso.slice(0, 10); if (d === today) return "Today"; if (d === addDays(today, 1)) return "Tomorrow";
  return dt(d).toLocaleDateString("en-IN", {weekday:"short", day:"numeric", month:"short"}); };
let serverOffset = 0;  // the server clock is in the salon's time zone; compare against it, not the viewer's clock
const ago = iso => { const s = (Date.now() + serverOffset - dt(iso)) / 1000; if (s < 45) return "just now"; if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago"; return dt(iso).toLocaleDateString("en-IN", {day:"numeric", month:"short"}); };
const seen = new Set(); let first = true; let selected = null; let state = null; let lastChat = "", lastOlder = "";
const openCalls = new Set(); let liveSid = null;
const fresh = key => { const f = !first && !seen.has(key); seen.add(key); return f ? "new" : ""; };
const who = p => p && p.startsWith("client:") ? "🌐 Web demo" : (p || "");
const langBadge = l => l === "hindi" ? '<span class="badge hi">हिंदी</span>' : l ? '<span class="badge">EN</span>' : "";

function kpis(d) {
  const today = d.now.slice(0, 10);
  const madeToday = d.bookings.filter(b => b.created_at.slice(0, 10) === today && b.status === "booked");
  const rescued = d.offers.filter(o => o.status === "accepted");
  const rescuedRefs = new Set(rescued.map(o => o.booking_ref));
  const callsToday = d.calls.filter(c => c.started_at.slice(0, 10) === today);
  const hi = d.calls.filter(c => c.language === "hindi").length, en = d.calls.length - hi;
  q("k-rev").textContent = rupees(madeToday.reduce((s, b) => s + (d.prices[b.service] || 0), 0));
  q("k-rev-sub").textContent = madeToday.length + (madeToday.length === 1 ? " booking" : " bookings");
  q("k-calls").textContent = callsToday.length;
  q("k-calls-sub").textContent = callsToday.some(c => !c.ended_at) ? "a call is live now" : "today, day and night";
  q("k-rescued").textContent = rupees(d.bookings.filter(b => rescuedRefs.has(b.ref)).reduce((s, b) => s + (d.prices[b.service] || 0), 0));
  q("k-rescued-sub").textContent = rescued.length + (rescued.length === 1 ? " cancelled slot refilled" : " cancelled slots refilled");
  q("k-wait").textContent = d.waitlist.filter(w => w.status === "waiting").length;
  q("k-lang").textContent = d.calls.length ? `${en} / ${hi}` : "–";
  return rescuedRefs;
}

function schedule(d, rescuedRefs) {
  const today = d.now.slice(0, 10);
  if (!selected) {
    const next = d.bookings.find(b => b.status === "booked");
    selected = next ? next.start.slice(0, 10) : today;
  }
  q("tabs").innerHTML = d.days.map(x => `<button class="tab ${x.date === selected ? "on" : ""}" data-day="${x.date}">${esc(dayLabel(x.date, today))}</button>`).join("");
  const day = d.days.find(x => x.date === selected) || d.days[0];
  if (!day.open) { q("schedule").innerHTML = '<div class="closed">Closed this day.</div>'; return; }
  const [oh, om] = day.open.split(":").map(Number), [ch, cm] = day.close.split(":").map(Number);
  const startMin = oh * 60 + om, endMin = ch * 60 + cm, PX = 1.6;  // pixels per minute
  const items = d.bookings.filter(b => b.start.slice(0, 10) === selected)
    .map(b => { const t = dt(b.start); return {...b, s: t.getHours() * 60 + t.getMinutes()}; })
    .sort((a, b) => a.s - b.s || (a.status === "booked" ? -1 : 1));
  // Active bookings fill the real chairs; cancelled ones sit in a ghost lane on the right.
  const lanes = [], hasCancelled = items.some(i => i.status !== "booked");
  items.forEach(it => {
    if (it.status !== "booked") { it.lane = d.capacity; return; }
    let l = lanes.findIndex(end => end <= it.s); if (l === -1) { l = lanes.length; lanes.push(0); }
    lanes[l] = it.s + it.minutes; it.lane = l;
  });
  let html = items.length ? "" : '<div class="empty" style="padding:4px 0 10px">No bookings this day yet.</div>';
  html += `<div class="sched" style="height:${(endMin - startMin) * PX + 10}px">`;
  for (let m = Math.ceil(startMin / 60) * 60; m <= endMin; m += 60) {
    const h = m / 60, label = (h % 12 || 12) + (h < 12 ? " am" : " pm");
    html += `<div class="hour" style="top:${(m - startMin) * PX}px"><span>${label}</span></div>`;
  }
  const now = dt(d.now), nowMin = now.getHours() * 60 + now.getMinutes();
  if (selected === today && nowMin > startMin && nowMin < endMin) html += `<div class="nowline" style="top:${(nowMin - startMin) * PX}px"></div>`;
  items.forEach(it => {
    const cls = it.status !== "booked" ? "cancelled" : rescuedRefs.has(it.ref) ? "rescued" : "booked";
    // active chairs share most of the width; the cancelled "ghost" lane stays narrow
    const active = Math.max(d.capacity, lanes.length), ghostW = hasCancelled ? 26 : 0, laneW = (100 - ghostW) / active;
    const left = it.lane >= active ? 100 - ghostW : it.lane * laneW, w = it.lane >= active ? ghostW : laneW;
    const h = Math.max(it.minutes * PX - 4, 22), compact = h < 52;
    const rem = {calling:'<span class="badge warn">📞 reminding…</span>', confirmed:'<span class="badge ok">✓ confirmed</span>',
                 no_answer:'<span class="badge">SMS reminder sent</span>', no_decision:'<span class="badge">reminded</span>'}[it.reminder_status] || "";
    const tag = (cls === "rescued" ? ' <span class="badge ok">refilled from waitlist</span>' : cls === "cancelled" ? ' <span class="badge">cancelled</span>' : "")
      + (cls !== "cancelled" && rem ? " " + rem : "");
    const meta = `${time(it.start)} · ${esc(it.service)} · ${rupees(d.prices[it.service])} · #${esc(it.ref)}`;
    html += `<div class="appt ${cls} ${compact ? "compact" : ""} ${fresh("b" + it.ref + it.status)}" style="top:${(it.s - startMin) * PX + 2}px;height:${h}px;left:calc(${left}% + 4px);width:calc(${w}% - 8px)">
      <div class="txt"><b>${esc(it.customer_name)}</b> ${langBadge(it.language)}${tag}${compact ? ` <span class="meta">${meta}</span>` : `<div class="meta">${meta}</div>`}</div>
      ${it.status === "booked" ? `<span class="act">${SANDBOX ? "" : `<button class="btn ghost" data-remind="${esc(it.ref)}" title="Swagat calls the customer now to confirm">Remind</button>`}
        <button class="btn ghost" data-cancel="${esc(it.ref)}">Cancel</button></span>` : ""}</div>`;
  });
  q("schedule").innerHTML = html + "</div>";
}

function liveCall(d) {
  const c = d.calls[0];
  if (!c) return;
  const live = !c.ended_at;
  q("callhead").innerHTML = `<h2>${live ? "Live call" : "Last call"}</h2>
    ${live ? '<span class="pill live"><span class="dot"></span>On the line</span>' : `<span class="badge">${esc(c.outcome || "completed")}</span>`}
    ${langBadge(c.language)}<span class="when" style="margin-left:auto">${esc(who(c.phone))} · ${ago(c.started_at)}</span>`;
  liveSid = live && (d.live || []).includes(c.call_sid) ? c.call_sid : null;
  q("ownerctl").style.display = liveSid && !SANDBOX ? "flex" : "none";
  q("takeover").style.display = d.can_takeover ? "" : "none";
  const key = c.call_sid + c.transcript.length + live;
  if (key !== lastChat) {
    lastChat = key;
    const chat = q("chat");
    const bubbles = c.transcript.map(t => t.role === "owner"
      ? `<div class="msg owner">🤫 You whispered: ${esc(t.text)}</div>`
      : `<div class="msg ${t.role === "caller" ? "caller" : "agent"}">${esc(t.text)}<small>${t.role === "caller" ? "Caller" : "Swagat"} · ${time(t.at)}</small></div>`).join("");
    const typing = live && c.transcript.length && c.transcript[c.transcript.length - 1].role === "caller" ? '<div class="typing">Swagat is replying…</div>' : "";
    chat.innerHTML = bubbles + typing || '<div class="empty">Connecting…</div>';
    chat.scrollTop = chat.scrollHeight;
  }
  const older = d.calls.slice(1);
  q("older").style.display = older.length ? "" : "none";
  // Re-render only when something changed, and keep the calls the owner opened open.
  const olderKey = older.map(o => o.call_sid + o.transcript.length + (o.ended_at || "")).join("|");
  if (olderKey !== lastOlder) {
    lastOlder = olderKey;
    q("oldcalls").innerHTML = older.map(o => `<details class="oc" data-sid="${esc(o.call_sid)}" ${openCalls.has(o.call_sid) ? "open" : ""}>
      <summary><span class="chev">▸</span><span class="grow"><b>${esc(who(o.phone))}</b> · ${esc(o.outcome || "completed")} ${langBadge(o.language)}</span>
        <span class="when">${ago(o.started_at)} · ${o.transcript.length} lines</span></summary>
      <div class="ocbody">${o.transcript.map(t => t.role === "owner" ? `<div class="msg owner">🤫 ${esc(t.text)}</div>` : `<div class="msg ${t.role === "caller" ? "caller" : "agent"}">${esc(t.text)}<small>${t.role === "caller" ? "Caller" : "Swagat"} · ${time(t.at)}</small></div>`).join("")}</div>
    </details>`).join("");
  }
}

function waitlist(d) {
  const label = {calling:["📞","call","Calling now…"], accepted:["✅","ok","Took the slot"], declined:["✋","","Said no"],
                 no_answer:["📵","","No answer, trying the next person"], no_decision:["☎️","","Hung up"], taken:["⏱","","Slot already taken"], failed:["⚠️","","Call failed"]};
  const today = d.now.slice(0, 10);
  const offers = d.offers.map(o => { const [i, c, t] = label[o.status] || ["•", "", o.status];
    return `<div class="row ${fresh("o" + o.id + o.status)}"><div class="ico ${c}">${i}</div><div class="grow"><b>${esc(o.customer_name)}</b> · ${esc(t)}
      <div class="when">${esc(o.service)} · ${dayLabel(o.slot_start, today)} ${time(o.slot_start)}${o.booking_ref ? " · booked #" + esc(o.booking_ref) : ""}</div></div>
      <div class="when">${ago(o.updated_at)}</div></div>`; }).join("");
  const waiting = d.waitlist.filter(w => w.status === "waiting").map(w =>
    `<div class="row ${fresh("w" + w.id)}"><div class="ico">⏳</div><div class="grow"><b>${esc(w.customer_name)}</b> is waiting ${langBadge(w.language)}
      <div class="when">${esc(w.service)} · ${dayLabel(w.day, today)}${w.earliest || w.latest ? " · " + esc(w.earliest || "open") + "–" + esc(w.latest || "close") : " · any time"}</div></div>
      <div class="when">${esc(who(w.phone))}</div></div>`).join("");
  q("waitlist").innerHTML = (offers || waiting) ? offers + waiting
    : '<div class="empty">Nobody waiting. When a time is full, Swagat offers callers the waitlist and calls them back automatically.</div>';
}

function activity(d) {
  const today = d.now.slice(0, 10), ev = [];
  d.bookings.forEach(b => {
    ev.push({at: b.created_at, ico: "📅", cls: "ok", text: `<b>${esc(b.customer_name)}</b> booked ${esc(b.service)}, ${dayLabel(b.start, today)} ${time(b.start)}`});
    if (b.reminder_at && b.reminder_status) ev.push({at: b.reminder_at, ico: b.reminder_status === "confirmed" ? "✓" : "🔔", cls: b.reminder_status === "confirmed" ? "ok" : "call",
      text: {calling: `Swagat is calling <b>${esc(b.customer_name)}</b> with a reminder`, confirmed: `<b>${esc(b.customer_name)}</b> confirmed for ${time(b.start)}`,
             no_answer: `<b>${esc(b.customer_name)}</b> didn't answer, so Swagat sent an SMS reminder`, cancelled: `<b>${esc(b.customer_name)}</b> cancelled on the reminder call`,
             rescheduled: `<b>${esc(b.customer_name)}</b> moved their booking on the reminder call`, no_decision: `Reminder call to <b>${esc(b.customer_name)}</b> ended`}[b.reminder_status] || ""});
    if (b.cancelled_at) ev.push({at: b.cancelled_at, ico: "✖", cls: "", text: `<b>${esc(b.customer_name)}</b> cancelled the ${time(b.start)} ${esc(b.service)}`});
  });
  d.offers.forEach(o => ev.push({at: o.created_at, ico: "📞", cls: "call", text: `Swagat called <b>${esc(o.customer_name)}</b> about the freed ${time(o.slot_start)} slot`}));
  d.messages.forEach(m => ev.push({at: m.created_at, ico: "✉️", cls: "msg", text: `Message from <b>${esc(m.caller_name)}</b>`}));
  d.waitlist.forEach(w => ev.push({at: w.created_at, ico: "⏳", cls: "", text: `<b>${esc(w.customer_name)}</b> joined the waitlist`}));
  ev.sort((a, b) => b.at.localeCompare(a.at));
  q("activity").innerHTML = ev.length ? ev.slice(0, 10).map(e => `<div class="row"><div class="ico ${e.cls}">${e.ico}</div><div class="grow">${e.text}</div><div class="when">${ago(e.at)}</div></div>`).join("")
    : '<div class="empty">Nothing yet.</div>';
}

function messages(d) {
  q("messages").innerHTML = d.messages.length ? d.messages.map(m => `<div class="row ${fresh("m" + m.id)}"><div class="ico msg">✉️</div><div class="grow"><b>${esc(m.caller_name)}</b>
    ${m.urgent ? '<span class="badge warn">urgent</span>' : ""}<div>${esc(m.message)}</div><div class="when">${esc(who(m.phone))}</div></div><div class="when">${ago(m.created_at)}</div></div>`).join("")
    : '<div class="empty">No messages.</div>';
}

async function refresh() {
  try {
    const r = await fetch("/api/state?" + qs());
    if (!r.ok) throw new Error(r.status);
    state = await r.json();
    serverOffset = dt(state.now) - Date.now();
    const rescued = kpis(state);
    schedule(state, rescued); liveCall(state); waitlist(state); activity(state); messages(state);
    q("status").className = "pill"; q("status").innerHTML = '<span class="dot"></span>Online';
    first = false;
  } catch (e) {
    q("status").className = "pill off"; q("status").innerHTML = '<span class="dot"></span>Reconnecting…';
  }
}

document.addEventListener("toggle", (e) => {
  const sid = e.target.dataset && e.target.dataset.sid;
  if (sid) e.target.open ? openCalls.add(sid) : openCalls.delete(sid);
}, true);

document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-day],[data-cancel],[data-remind]");
  if (!t) return;
  if (t.dataset.day) { selected = t.dataset.day; if (state) schedule(state, kpis(state)); return; }
  if (t.dataset.remind) {
    if (!confirm("Swagat will call this customer now to confirm booking #" + t.dataset.remind + ".")) return;
    t.disabled = true;
    await fetch(`/api/bookings/${encodeURIComponent(t.dataset.remind)}/remind?token=` + encodeURIComponent(token), {method: "POST"});
    refresh(); return;
  }
  const ref = t.dataset.cancel;
  if (!confirm("Cancel booking #" + ref + "?\n\nSwagat will phone the waitlist to fill the slot.")) return;
  t.disabled = true;
  await fetch(`/api/bookings/${encodeURIComponent(ref)}/cancel?` + qs(), {method: "POST"});
  refresh();
});

q("callme").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = e.target.querySelector("button"), msg = q("callmsg");
  btn.disabled = true; msg.textContent = "Calling…";
  try {
    const r = await fetch("/api/call-me?token=" + encodeURIComponent(token), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({to: q("callto").value.trim()})
    });
    const d = await r.json();
    msg.textContent = r.ok ? "Your phone will ring in a few seconds." : (d.detail || "Could not place the call.");
  } catch (err) { msg.textContent = "Could not reach the server."; }
  setTimeout(() => { btn.disabled = false; }, 8000);
});

q("ownerctl").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = q("whisper").value.trim();
  if (!text || !liveSid) return;
  q("whisper").value = "";
  await fetch(`/api/calls/${encodeURIComponent(liveSid)}/whisper?token=` + encodeURIComponent(token), {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({text})});
  refresh();
});
q("takeover").addEventListener("click", async () => {
  if (!liveSid || !confirm("Connect this caller to your phone now?")) return;
  q("takeover").disabled = true;
  const r = await fetch(`/api/calls/${encodeURIComponent(liveSid)}/takeover?token=` + encodeURIComponent(token), {method: "POST"});
  if (!r.ok) { const d = await r.json(); alert(d.detail || "Couldn't take over."); }
  setTimeout(() => { q("takeover").disabled = false; }, 5000);
});

if (SANDBOX) {  // a visitor-made demo: view and cancel only, no outbound calls
  q("callme").style.display = "none";
  q("status").insertAdjacentHTML("afterend", '<span class="badge" style="margin-left:6px">Demo receptionist · private link</span>');
}
refresh(); setInterval(refresh, 2000);
</script>
</body>
</html>
"""
