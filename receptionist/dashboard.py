"""The owner's live dashboard: bookings, messages and call transcripts, refreshed every few seconds."""

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{BUSINESS}} · Swagat dashboard</title>
<style>
  :root { --bg:#f6f5f2; --card:#fff; --ink:#1d1d1f; --muted:#6e6e73; --line:#e6e4df; --accent:#0f766e; --warn:#b45309; }
  * { box-sizing: border-box; }
  body { margin:0; font:15px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--ink); }
  header { padding:20px 28px; display:flex; align-items:baseline; gap:12px; border-bottom:1px solid var(--line); background:var(--card); }
  header h1 { margin:0; font-size:20px; }
  header .live { color:var(--accent); font-size:13px; }
  main { display:grid; grid-template-columns: 1.3fr 1fr; gap:20px; padding:24px 28px; max-width:1280px; }
  section { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px 18px; }
  h2 { margin:0 0 12px; font-size:15px; letter-spacing:.02em; text-transform:uppercase; color:var(--muted); }
  table { width:100%; border-collapse:collapse; }
  td, th { text-align:left; padding:8px 6px; border-top:1px solid var(--line); vertical-align:top; }
  th { font-weight:600; color:var(--muted); font-size:13px; border-top:none; }
  .cancelled td { color:var(--muted); text-decoration:line-through; }
  .new { animation: flash 2.5s ease-out; }
  @keyframes flash { from { background:#ccfbf1; } to { background:transparent; } }
  .tag { display:inline-block; font-size:12px; padding:1px 8px; border-radius:99px; background:#eef2f1; color:var(--accent); }
  .tag.urgent { background:#fef3c7; color:var(--warn); }
  .call { border-top:1px solid var(--line); padding:10px 0; }
  .call summary { cursor:pointer; }
  .turn { margin:6px 0 0 4px; }
  .turn b { display:inline-block; width:58px; color:var(--muted); font-weight:600; }
  .empty { color:var(--muted); }
  .callme { margin-left:auto; display:flex; gap:8px; align-items:center; }
  .callme input { font:inherit; padding:7px 10px; border:1px solid var(--line); border-radius:8px; width:170px; }
  .callme button { font:inherit; padding:7px 14px; border:0; border-radius:8px; background:var(--accent); color:#fff; cursor:pointer; }
  .callme button:disabled { opacity:.6; cursor:default; }
  .mini { font:inherit; font-size:12px; padding:3px 10px; border:1px solid var(--line); border-radius:6px; background:#fff; cursor:pointer; }
  #callmsg { font-size:13px; color:var(--muted); max-width:320px; }
  @media (max-width: 900px) { main { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<header><h1>{{BUSINESS}}</h1><span class="live" id="status">● live</span>
  <form id="callme" class="callme">
    <input id="callto" type="tel" value="{{OWNER_PHONE}}" placeholder="+919876543210" aria-label="Phone number to call">
    <button type="submit">📞 Call me</button><span id="callmsg"></span>
  </form>
</header>
<main>
  <div style="display:grid; gap:20px">
    <section><h2>Bookings</h2><div id="bookings" class="empty">No bookings yet.</div></section>
    <section><h2>Waitlist auto-fill</h2><div id="offers" class="empty">When a booking is cancelled, Swagat phones the waitlist here.</div>
      <div id="waitlist" class="empty" style="margin-top:12px"></div></section>
    <section><h2>Messages for you</h2><div id="messages" class="empty">No messages yet.</div></section>
  </div>
  <section><h2>Recent calls</h2><div id="calls" class="empty">No calls yet.</div></section>
</main>
<script>
const token = new URLSearchParams(location.search).get("token") || "";
const seen = new Set(); let first = true;
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const when = iso => new Date(iso).toLocaleString("en-IN", {weekday:"short", day:"numeric", month:"short", hour:"numeric", minute:"2-digit"});
function mark(key) { const fresh = !first && !seen.has(key); seen.add(key); return fresh ? "new" : ""; }

async function refresh() {
  try {
    const r = await fetch("/api/state?token=" + encodeURIComponent(token));
    if (!r.ok) throw new Error(r.status);
    const d = await r.json();
    document.getElementById("status").textContent = "● live";

    document.getElementById("bookings").innerHTML = d.bookings.length ? `<table>
      <tr><th>When</th><th>Name</th><th>Service</th><th>Ref</th><th>Lang</th><th></th></tr>
      ${d.bookings.map(b => `<tr class="${b.status === "cancelled" ? "cancelled" : ""} ${mark("b" + b.ref + b.status)}">
        <td>${when(b.start)}</td><td>${esc(b.customer_name)}<br><small>${esc(b.phone)}</small></td>
        <td>${esc(b.service)}</td><td>${esc(b.ref)}</td><td><span class="tag">${esc(b.language || "")}</span></td>
        <td>${b.status === "booked" ? `<button class="mini" data-cancel="${esc(b.ref)}">Cancel</button>` : ""}</td></tr>`).join("")}
    </table>` : "No bookings yet.";

    const label = {calling: "📞 calling…", accepted: "✅ took the slot", declined: "declined", no_answer: "no answer",
                   no_decision: "hung up", taken: "slot already taken", failed: "call failed"};
    document.getElementById("offers").innerHTML = d.offers.length ? `<table>
      ${d.offers.map(o => `<tr class="${mark("o" + o.id + o.status)}"><td>${when(o.slot_start)}</td>
        <td><b>${esc(o.customer_name)}</b> <small>${esc(o.phone)}</small><br>${esc(o.service)}</td>
        <td><span class="tag ${o.status === "accepted" ? "" : o.status === "calling" ? "urgent" : ""}">${label[o.status] || esc(o.status)}</span></td></tr>`).join("")}
    </table>` : "When a booking is cancelled, Swagat phones the waitlist here.";
    const waiting = d.waitlist.filter(w => w.status === "waiting");
    document.getElementById("waitlist").innerHTML = waiting.length ? `<small><b>Waiting:</b> ` +
      waiting.map(w => `${esc(w.customer_name)} (${esc(w.service)}, ${esc(w.day)}${w.earliest || w.latest ? ", " + esc(w.earliest || "open") + "–" + esc(w.latest || "close") : ""})`).join(" · ") + `</small>` : "";

    document.getElementById("messages").innerHTML = d.messages.length ? `<table>
      ${d.messages.map(m => `<tr class="${mark("m" + m.id)}"><td>${when(m.created_at)}</td>
        <td><b>${esc(m.caller_name)}</b> <small>${esc(m.phone)}</small> ${m.urgent ? '<span class="tag urgent">urgent</span>' : ""}<br>${esc(m.message)}</td></tr>`).join("")}
    </table>` : "No messages yet.";

    document.getElementById("calls").innerHTML = d.calls.length ? d.calls.map((c, i) => `
      <details class="call ${mark("c" + c.call_sid)}" ${i === 0 ? "open" : ""}>
        <summary>${when(c.started_at)} · ${esc(c.phone)} · ${c.ended_at ? esc(c.outcome || "completed") : '<span class="tag">on call</span>'}
          ${c.language ? `<span class="tag">${esc(c.language)}</span>` : ""}</summary>
        ${c.transcript.map(t => `<div class="turn"><b>${t.role === "caller" ? "Caller" : "Swagat"}</b>${esc(t.text)}</div>`).join("")}
      </details>`).join("") : "No calls yet.";
    first = false;
  } catch (e) {
    document.getElementById("status").textContent = "○ reconnecting…";
  }
}
document.addEventListener("click", async (e) => {
  const ref = e.target.dataset && e.target.dataset.cancel;
  if (!ref || !confirm("Cancel booking " + ref + "? Swagat will offer the slot to the waitlist.")) return;
  e.target.disabled = true;
  await fetch(`/api/bookings/${encodeURIComponent(ref)}/cancel?token=` + encodeURIComponent(token), {method: "POST"});
  refresh();
});
document.getElementById("callme").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = e.target.querySelector("button"), msg = document.getElementById("callmsg");
  btn.disabled = true; msg.textContent = "Calling…";
  try {
    const r = await fetch("/api/call-me?token=" + encodeURIComponent(token), {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({to: document.getElementById("callto").value.trim()})
    });
    const d = await r.json();
    msg.textContent = r.ok ? "Your phone will ring in a few seconds." : (d.detail || "Could not place the call.");
  } catch (err) { msg.textContent = "Could not reach the server."; }
  setTimeout(() => { btn.disabled = false; }, 8000);
});
refresh(); setInterval(refresh, 3000);
</script>
</body>
</html>
"""
