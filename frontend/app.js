"use strict";

// World frame from the backend: x = east, y = north, meters.
// Screen frame: x = right, y = down, CSS pixels.

const PHASES = {
  PARKED:        { color: "--st-parked", label: "parked" },
  START_PENDING: { color: "--st-hold",   label: "waiting start" },
  PUSHBACK:      { color: "--st-push",   label: "pushback" },
  TAXIING:       { color: "--st-taxi",   label: "taxi" },
  HOLDING_SHORT: { color: "--st-hold",   label: "holding" },
  LINE_UP:       { color: "--st-runway", label: "line-up" },
  TAKEOFF_ROLL:  { color: "--st-runway", label: "takeoff" },
  AIRBORNE:      { color: "--st-air",    label: "climb" },
};
const LEGEND = [
  ["--st-parked", "Parked"], ["--st-push", "Pushback"], ["--st-taxi", "Taxi"],
  ["--st-hold", "Waiting"], ["--st-runway", "On runway"], ["--st-air", "Airborne"],
];
const STAND_TYPES = ["gate", "parking"];
const CLIMB_OUT_MARGIN_M = 300;   // extra world space east of the runway end, to watch the climb-out
const TAXIWAY_WIDTH_M = 23;
const STAND_PAD_M = 60;

const $ = (id) => document.getElementById(id);
const canvas = $("scope");
const ctx = canvas.getContext("2d");
const root = getComputedStyle(document.documentElement);
const C = {};
for (const n of ["--field", "--pavement", "--asphalt", "--marking", "--taxi-line", "--stop-bar", "--muted", "--text",
                 "--st-parked", "--st-push", "--st-taxi", "--st-hold", "--st-runway", "--st-air"]) {
  C[n] = root.getPropertyValue(n).trim();
}
const FONT_DATA = root.getPropertyValue("--font-data").trim();
// A taxiing aircraft stopped by ground control is shown as waiting for that node.
const phaseOf = (a) => (a.state === "TAXIING" && a.waiting_for)
  ? { color: "--st-hold", label: `hold ${a.waiting_for}` }
  : PHASES[a.state] || PHASES.PARKED;
const colorOf = (a) => C[phaseOf(a).color];

let airport = null;
let snap = null;
let view = { scale: 1, ox: 0, oy: 0, minX: 0, maxY: 0 };
let drawPending = false;

// --- geometry & view ----------------------------------------------------------

function toScreen(x, y) {
  return [view.ox + (x - view.minX) * view.scale, view.oy + (view.maxY - y) * view.scale];
}

function toWorld(sx, sy) {
  return [view.minX + (sx - view.ox) / view.scale, view.maxY - (sy - view.oy) / view.scale];
}

function computeView() {
  if (!airport) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  const xs = Object.values(airport.nodes).map((n) => n.x);
  const ys = Object.values(airport.nodes).map((n) => n.y);
  for (const b of airport.buildings || []) { ys.push(b.y1, b.y2); }
  const minX = Math.min(...xs), maxX = Math.max(...xs) + CLIMB_OUT_MARGIN_M;
  const minY = Math.min(...ys) - STAND_PAD_M, maxY = Math.max(...ys) + 120;
  const pad = { l: 60, r: 40, t: 70, b: 70 };
  const scale = Math.min((w - pad.l - pad.r) / (maxX - minX), (h - pad.t - pad.b) / (maxY - minY));
  const usedW = (maxX - minX) * scale, usedH = (maxY - minY) * scale;
  view = {
    scale, minX, maxY,
    ox: pad.l + (w - pad.l - pad.r - usedW) / 2,
    oy: pad.t + (h - pad.t - pad.b - usedH) / 2,
  };
}

function zoomAt(sx, sy, factor) {
  const [wx, wy] = toWorld(sx, sy);
  view.scale = Math.min(40, Math.max(0.05, view.scale * factor));
  view.ox = sx - (wx - view.minX) * view.scale;
  view.oy = sy - (view.maxY - wy) * view.scale;
  requestDraw();
}

canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  zoomAt(e.offsetX, e.offsetY, Math.exp(-e.deltaY * 0.0015));
}, { passive: false });

let drag = null;
canvas.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY }; canvas.setPointerCapture(e.pointerId); });
canvas.addEventListener("pointermove", (e) => {
  if (!drag) return;
  view.ox += e.clientX - drag.x;
  view.oy += e.clientY - drag.y;
  drag = { x: e.clientX, y: e.clientY };
  requestDraw();
});
canvas.addEventListener("pointerup", () => { drag = null; });
canvas.addEventListener("dblclick", () => { computeView(); requestDraw(); });

function resize() {
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(canvas.clientWidth * dpr);
  canvas.height = Math.round(canvas.clientHeight * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  computeView();
  requestDraw();
}

// --- drawing ----------------------------------------------------------------

function requestDraw() {
  if (drawPending) return;
  drawPending = true;
  requestAnimationFrame(() => { drawPending = false; draw(); });
}

function strokeEdges(kinds, width, style) {
  ctx.lineWidth = width;
  ctx.strokeStyle = style;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const e of airport.edges) {
    if (!kinds.includes(e.kind)) continue;
    const a = airport.nodes[e.from], b = airport.nodes[e.to];
    ctx.beginPath();
    ctx.moveTo(...toScreen(a.x, a.y));
    ctx.lineTo(...toScreen(b.x, b.y));
    ctx.stroke();
  }
}

function label(text, x, y, { font = `600 14px ${FONT_DATA}`, fill = C["--muted"], align = "center" } = {}) {
  ctx.font = font;
  ctx.textAlign = align;
  ctx.textBaseline = "middle";
  ctx.fillStyle = fill;
  ctx.fillText(text, x, y);
}

function drawRunway() {
  const rw = airport.runway;
  const a = airport.nodes[rw.threshold], b = airport.nodes[rw.end];
  const [ax, ay] = toScreen(a.x, a.y), [bx, by] = toScreen(b.x, b.y);
  const width = Math.max(14, rw.width_m * view.scale);
  const len = Math.hypot(bx - ax, by - ay);

  ctx.save();
  ctx.translate(ax, ay);
  ctx.rotate(Math.atan2(by - ay, bx - ax));
  ctx.fillStyle = C["--asphalt"];
  ctx.fillRect(-6, -width / 2, len + 12, width);
  ctx.strokeStyle = C["--marking"];
  ctx.lineWidth = 1;
  ctx.strokeRect(-6, -width / 2 + 1.5, len + 12, width - 3);
  const keys = 6, keyW = (width - 6) / (keys * 2 - 1);            // threshold "piano keys"
  ctx.fillStyle = C["--marking"];
  for (const x0 of [2, len - 14]) {
    for (let i = 0; i < keys; i++) ctx.fillRect(x0, -width / 2 + 3 + i * keyW * 2, 12, keyW);
  }
  ctx.setLineDash([14, 10]);                                       // centreline
  ctx.beginPath();
  ctx.moveTo(40, 0);
  ctx.lineTo(len - 40, 0);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.restore();

  const [d1, d2] = rw.id.split("/");
  const font = `700 ${Math.max(14, Math.min(22, width * 0.6))}px ${FONT_DATA}`;
  label(d1, ax - width * 0.9 - 6, ay, { font, fill: C["--marking"] });
  label(d2, bx + width * 0.9 + 6, by, { font, fill: C["--marking"] });
}

function drawStopBar() {
  const hpId = airport.runway.holding_point;
  const hp = airport.nodes[hpId];
  const into = airport.edges.find((e) => e.kind === "taxiway" && (e.to === hpId || e.from === hpId));
  if (!into) return;
  const other = airport.nodes[into.from === hpId ? into.to : into.from];
  const [hx, hy] = toScreen(hp.x, hp.y), [ox, oy] = toScreen(other.x, other.y);
  const len = Math.hypot(hx - ox, hy - oy) || 1;
  const px = -(hy - oy) / len, py = (hx - ox) / len;
  const half = Math.max(6, (TAXIWAY_WIDTH_M * view.scale) / 2 + 3);
  const crossing = snap && snap.aircraft.some((a) => a.state === "LINE_UP");
  ctx.fillStyle = crossing ? "#6fcf8e" : C["--stop-bar"];
  for (let i = 0; i < 5; i++) {
    const t = -half + (2 * half * i) / 4;
    ctx.beginPath();
    ctx.arc(hx + px * t, hy + py * t, 2.2, 0, Math.PI * 2);
    ctx.fill();
  }
  label(hpId, hx - half - 16, hy, { font: `600 12px ${FONT_DATA}` });
}

function drawLayout() {
  for (const b of airport.buildings || []) {
    const [x1, y1] = toScreen(b.x1, b.y1), [x2, y2] = toScreen(b.x2, b.y2);
    ctx.fillStyle = "#26343e";
    ctx.fillRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    label(b.name, (x1 + x2) / 2, (y1 + y2) / 2, { font: `500 13px ${FONT_DATA}` });
  }

  const pave = Math.max(5, TAXIWAY_WIDTH_M * view.scale);
  strokeEdges(["taxiway", "apron"], pave, C["--pavement"]);

  const pad = Math.max(16, STAND_PAD_M * view.scale);
  for (const [id, n] of Object.entries(airport.nodes)) {
    if (!STAND_TYPES.includes(n.type)) continue;
    const [x, y] = toScreen(n.x, n.y);
    ctx.fillStyle = C["--pavement"];
    ctx.fillRect(x - pad / 2, y - pad / 2, pad, pad);
    if (n.type === "parking") {                         // remote stands: painted box outline
      ctx.strokeStyle = C["--taxi-line"];
      ctx.lineWidth = 1;
      ctx.strokeRect(x - pad / 2 + 2, y - pad / 2 + 2, pad - 4, pad - 4);
    }
    const below = n.type === "gate" ? -pad / 2 - 10 : pad / 2 + 12;   // gate labels sit away from the terminal
    label(id, x + (n.type === "gate" ? pad / 2 + 12 : 0), y + (n.type === "gate" ? 0 : below), { font: `600 14px ${FONT_DATA}` });
  }

  drawRunway();
  strokeEdges(["taxiway", "apron"], 1.3, C["--taxi-line"]);
  drawStopBar();

  for (const [id, n] of Object.entries(airport.nodes)) {
    if (n.type !== "taxiway") continue;
    const [x, y] = toScreen(n.x, n.y);
    label(id, x + 4, y - pave / 2 - 9, { font: `500 11px ${FONT_DATA}`, fill: "rgba(127,144,155,.75)", align: "left" });
  }
}

function drawReservations() {
  const byCs = Object.fromEntries(snap.aircraft.map((a) => [a.callsign, a]));
  for (const [node, cs] of Object.entries(snap.reservations || {})) {
    const n = airport.nodes[node];
    if (!n || STAND_TYPES.includes(n.type)) continue;     // stands are obviously held by whoever is parked there
    const [x, y] = toScreen(n.x, n.y);
    ctx.strokeStyle = byCs[cs] ? colorOf(byCs[cs]) : C["--text"];
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, 8, 0, Math.PI * 2);
    ctx.stroke();
  }
  // nodes someone is waiting for: red dashed ring
  ctx.setLineDash([3, 3]);
  ctx.strokeStyle = C["--stop-bar"];
  ctx.lineWidth = 1.5;
  for (const a of snap.aircraft) {
    if (!a.waiting_for || !airport.nodes[a.waiting_for]) continue;
    const n = airport.nodes[a.waiting_for];
    const [x, y] = toScreen(n.x, n.y);
    ctx.beginPath();
    ctx.arc(x, y, 13, 0, Math.PI * 2);
    ctx.stroke();
  }
  ctx.setLineDash([]);
}

function drawRemainingRoute(a) {
  if (!["PUSHBACK", "TAXIING"].includes(a.state) || a.route.length < 2) return;
  let acc = 0;
  const pts = [toScreen(a.x, a.y)];
  for (let i = 1; i < a.route.length; i++) {
    const p = airport.nodes[a.route[i - 1]], q = airport.nodes[a.route[i]];
    acc += Math.hypot(q.x - p.x, q.y - p.y);
    if (acc > a.s + 0.5) pts.push(toScreen(q.x, q.y));
  }
  if (pts.length < 2) return;
  ctx.strokeStyle = colorOf(a);
  ctx.globalAlpha = 0.45;
  ctx.lineWidth = 2;
  ctx.setLineDash([2, 5]);
  ctx.beginPath();
  ctx.moveTo(...pts[0]);
  for (const p of pts.slice(1)) ctx.lineTo(...p);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.globalAlpha = 1;
}

function drawAircraft(a) {
  const fill = colorOf(a);
  const [x, y] = toScreen(a.x, a.y);
  const s = 1.15;

  ctx.save();
  ctx.translate(x, y);
  ctx.rotate((a.heading * Math.PI) / 180);   // heading 0 = up on screen, clockwise
  ctx.scale(s, s);
  ctx.beginPath();                            // simple jet silhouette, nose pointing up
  const shape = [[0, -10], [1.6, -6], [1.6, -2], [9, 3], [9, 5], [1.6, 2.5], [1.2, 7], [4, 9], [4, 10.5], [0, 9.5]];
  for (const [px, py] of shape) ctx.lineTo(px, py);
  for (const [px, py] of shape.slice(1, -1).reverse()) ctx.lineTo(-px, py);
  ctx.closePath();
  ctx.fillStyle = fill;
  ctx.fill();
  ctx.lineWidth = 1.2 / s;
  ctx.strokeStyle = C["--field"];
  ctx.stroke();
  ctx.restore();

  const lx = x + 14, ly = y - 18;
  ctx.strokeStyle = fill;
  ctx.globalAlpha = 0.6;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(x + 6, y - 6);
  ctx.lineTo(lx - 2, ly + 8);
  ctx.stroke();
  ctx.globalAlpha = 1;

  const phase = phaseOf(a).label;
  const line2 = a.alt_ft > 0 ? `${phase} ${a.gs_kt} kt ${a.alt_ft} ft`
    : a.gs_kt > 0 ? `${phase} ${a.gs_kt} kt` : phase;
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  ctx.lineJoin = "round";
  ctx.lineWidth = 3;
  ctx.strokeStyle = C["--field"];
  for (const [text, font, dy] of [[a.callsign, `700 15px ${FONT_DATA}`, 0], [line2, `500 13px ${FONT_DATA}`, 14]]) {
    ctx.font = font;
    ctx.strokeText(text, lx, ly + dy);
    ctx.fillStyle = fill;
    ctx.fillText(text, lx, ly + dy);
  }
}

function draw() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  ctx.fillStyle = C["--field"];
  ctx.fillRect(0, 0, w, h);
  if (!airport) return;
  drawLayout();
  if (!snap) return;
  drawReservations();
  for (const a of snap.aircraft) drawRemainingRoute(a);
  const order = [...snap.aircraft].sort((p, q) => (p.state === "AIRBORNE") - (q.state === "AIRBORNE"));
  for (const a of order) drawAircraft(a);
}

// --- panel ------------------------------------------------------------------

const fmtClock = (t) => `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(Math.floor(t % 60)).padStart(2, "0")}`;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "dataset") Object.assign(node.dataset, v);
    else node[k] = v;
  }
  node.append(...children);
  return node;
}

function send(cmd) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(cmd));
}

let lastQueueKey = null, lastEventId = 0;
const rows = new Map();   // callsign -> { tr, phase, gs, alt, act }

function renderTraffic() {
  const tbody = $("traffic");
  const present = new Set();
  for (const a of snap.aircraft) {
    present.add(a.callsign);
    let r = rows.get(a.callsign);
    if (!r) {
      r = {
        phase: el("td"), gs: el("td", { className: "num" }), alt: el("td", { className: "num" }),
        act: el("td", { className: "act" }),
      };
      r.tr = el("tr", {}, el("td", { className: "cs", textContent: a.callsign }), r.phase, r.gs, r.alt, r.act);
      rows.set(a.callsign, r);
      tbody.append(r.tr);
    }
    const atStand = a.state === "PARKED" || a.state === "START_PENDING";
    r.phase.textContent = atStand ? `${phaseOf(a).label}, ${a.stand}` : phaseOf(a).label;
    r.gs.textContent = a.gs_kt;
    r.alt.textContent = a.alt_ft;
    r.tr.style.color = colorOf(a);

    const wantButton = a.state === "PARKED";
    const hasButton = !!r.act.firstChild;
    if (wantButton && !hasButton) {
      r.act.append(el("button", {
        className: "start", type: "button", textContent: "Start",
        title: a.stand_type === "gate" ? "Approve pushback request" : "Approve taxi-out request",
        dataset: { callsign: a.callsign },
      }));
    } else if (!wantButton && hasButton) {
      r.act.replaceChildren();
    }
  }
  for (const [cs, r] of rows) {
    if (!present.has(cs)) { r.tr.remove(); rows.delete(cs); }
  }
  let empty = tbody.querySelector("tr.empty");
  if (!snap.aircraft.length && !empty) {
    tbody.append(el("tr", { className: "empty" }, el("td", { colSpan: 5, textContent: "No traffic. Add an aircraft to a stand." })));
  } else if (snap.aircraft.length && empty) {
    empty.remove();
  }
  $("start-all-btn").disabled = !snap.aircraft.some((a) => a.state === "PARKED");
}

function renderStandOptions() {
  const held = snap.reservations || {};
  for (const opt of $("spawn-stand").querySelectorAll("option[value]:not([value=''])")) {
    const busy = opt.value in held;
    opt.disabled = busy;
    opt.textContent = busy ? `${opt.value} (occupied)` : opt.value;
  }
}

function renderPanel() {
  $("sim-clock").textContent = `T+ ${fmtClock(snap.t)}`;

  const rw = snap.runway;
  $("runway-strip").classList.toggle("busy", !!rw.occupied_by);
  $("rwy-status").textContent = rw.occupied_by ? `${rw.occupied_by} on runway` : "Runway free";

  const qKey = rw.queue.join(",");
  if (qKey !== lastQueueKey) {
    lastQueueKey = qKey;
    $("queue").replaceChildren(...(rw.queue.length
      ? rw.queue.map((cs) => el("li", { textContent: cs }))
      : [el("li", { className: "empty", textContent: "No one waiting." })]));
  }

  renderTraffic();
  renderStandOptions();

  const newest = snap.events.length ? snap.events[snap.events.length - 1].id : 0;
  if (newest !== lastEventId) {
    lastEventId = newest;
    $("log").replaceChildren(...[...snap.events].reverse().map((e) =>
      el("li", { className: e.kind },
        el("time", { textContent: fmtClock(e.t) }),
        el("span", { className: "cs", textContent: e.callsign || "SIM" }),
        el("span", { textContent: e.msg }))));
  }
}

function showFeedback(text, isError) {
  const fb = $("feedback");
  fb.classList.toggle("error", isError);
  fb.textContent = text;
}

// --- connection -------------------------------------------------------------

let ws = null, retryMs = 1000;

function setLink(up, text) {
  $("link").classList.toggle("up", up);
  $("link-text").textContent = text;
  $("spawn-btn").disabled = !up;
}

function onAirport(msg) {
  airport = msg;
  $("airport-name").textContent = msg.name;
  const groups = { gate: el("optgroup", { label: "Gates (pushback)" }), parking: el("optgroup", { label: "Parking (taxi out)" }) };
  for (const [id, n] of Object.entries(msg.nodes)) {
    if (groups[n.type]) groups[n.type].append(el("option", { value: id, textContent: id }));
  }
  $("spawn-stand").replaceChildren(el("option", { value: "", textContent: "First free" }), groups.gate, groups.parking);
  const [d1, d2] = msg.runway.id.split("/");
  $("rwy-a").textContent = d1;
  $("rwy-b").textContent = d2;
  computeView();
  requestDraw();
}

function onAck(msg) {
  if (!msg.ok) return showFeedback(msg.error, true);
  if (msg.command === "spawn") {
    showFeedback(`${msg.callsign} parked at ${msg.stand}. Press Start when it should leave.`, false);
    $("spawn-callsign").value = "";
  } else if (msg.command === "start_all") {
    showFeedback(msg.started.length ? `Started ${msg.started.join(", ")}.` : "No parked aircraft.", false);
  } else if (msg.command === "start") {
    showFeedback(`${msg.callsign} released from the stand.`, false);
  }
}

function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { retryMs = 1000; setLink(true, "Connected"); };
  ws.onclose = () => {
    setLink(false, "Reconnecting");
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, 8000);
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "airport") onAirport(msg);
    else if (msg.type === "snapshot") { snap = msg; renderPanel(); requestDraw(); }
    else if (msg.type === "ack") onAck(msg);
  };
}

$("spawn-btn").addEventListener("click", () => {
  const cmd = { type: "spawn" };
  const stand = $("spawn-stand").value;
  const cs = $("spawn-callsign").value.trim();
  if (stand) cmd.stand = stand;
  if (cs) cmd.callsign = cs.toUpperCase();
  send(cmd);
});
$("spawn-callsign").addEventListener("keydown", (e) => { if (e.key === "Enter") $("spawn-btn").click(); });
$("start-all-btn").addEventListener("click", () => send({ type: "start_all" }));
$("traffic").addEventListener("click", (e) => {
  const btn = e.target.closest("button.start");
  if (btn) { btn.disabled = true; send({ type: "start", callsign: btn.dataset.callsign }); }
});

$("legend").replaceChildren(
  ...LEGEND.map(([c, text]) => el("li", {}, Object.assign(el("i"), { style: `background:${C[c]}` }), text)),
  el("li", {}, el("i", { className: "ring" }), "Reserved node"),
  el("li", {}, el("i", { className: "ring blocked" }), "Requested, busy"),
);

new ResizeObserver(resize).observe(canvas);
if (document.fonts) document.fonts.ready.then(requestDraw);
setLink(false, "Connecting");
connect();
