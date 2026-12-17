"use strict";

// World frame from the backend: x = east, y = north, meters.
// Screen frame: x = right, y = down, CSS pixels.

const PHASES = {
  PARKED:        { color: "--st-parked", label: "parked" },
  START_PENDING: { color: "--st-hold",   label: "waiting start" },
  PUSHBACK:      { color: "--st-push",   label: "pushback" },
  TOWING:        { color: "--st-push",   label: "tow" },
  TAXIING:       { color: "--st-taxi",   label: "taxi" },
  HOLDING_SHORT: { color: "--st-hold",   label: "holding" },
  LINE_UP:       { color: "--st-runway", label: "line-up" },
  TAKEOFF_ROLL:  { color: "--st-runway", label: "takeoff" },
  AIRBORNE:      { color: "--st-air",    label: "climb" },
  HOLDING:       { color: "--st-arr",    label: "holding stack" },
  APPROACH:      { color: "--st-arr",    label: "final" },
  GO_AROUND:     { color: "--stop-bar",  label: "go-around" },
  LANDING_ROLL:  { color: "--st-runway", label: "landing" },
  TAXI_IN:       { color: "--st-arr",    label: "taxi in" },
};
const INBOUND = ["HOLDING", "APPROACH", "GO_AROUND"];
const LEGEND = [
  ["--st-parked", "Parked"], ["--st-push", "Tug"], ["--st-taxi", "Departure"], ["--st-arr", "Arrival"],
  ["--st-hold", "Waiting"], ["--st-runway", "On runway"], ["--st-air", "Airborne"],
];
const STAND_TYPES = ["gate", "parking"];
const CLIMB_OUT_MARGIN_M = 300;   // world space east of the runway end
const APPROACH_MARGIN_M = 600;    // world space west of the threshold
const TAXIWAY_WIDTH_M = 23;
const STAND_PAD_M = 60;

const $ = (id) => document.getElementById(id);
const canvas = $("scope");
const ctx = canvas.getContext("2d");
const root = getComputedStyle(document.documentElement);
const C = {};
for (const n of ["--field", "--pavement", "--asphalt", "--marking", "--taxi-line", "--stop-bar", "--muted", "--text",
                 "--st-parked", "--st-push", "--st-taxi", "--st-hold", "--st-runway", "--st-air", "--st-arr"]) {
  C[n] = root.getPropertyValue(n).trim();
}
const FONT_DATA = root.getPropertyValue("--font-data").trim();

// A taxiing aircraft stopped by ground control is shown as waiting for that node.
function phaseOf(a) {
  if (["TAXIING", "TAXI_IN", "TOWING"].includes(a.state) && a.waiting_for) {
    return { color: "--st-hold", label: `hold ${a.waiting_for}` };
  }
  if (a.state === "START_PENDING" && a.intent === "tow") return { color: "--st-hold", label: "waiting tow" };
  return PHASES[a.state] || PHASES.PARKED;
}
const colorOf = (a) => C[phaseOf(a).color];
const km = (m) => `${(m / 1000).toFixed(1)} km`;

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
  for (const b of airport.buildings || []) ys.push(b.y1, b.y2);
  const minX = Math.min(...xs) - APPROACH_MARGIN_M, maxX = Math.max(...xs) + CLIMB_OUT_MARGIN_M;
  const minY = Math.min(...ys) - STAND_PAD_M, maxY = Math.max(...ys) + 120;
  const pad = { l: 40, r: 40, t: 70, b: 70 };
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
  view.scale = Math.min(40, Math.max(0.02, view.scale * factor));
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

// --- drawing helpers ------------------------------------------------------------

function requestDraw() {
  if (drawPending) return;
  drawPending = true;
  requestAnimationFrame(() => { drawPending = false; draw(); });
}

function line(points, { color, width = 1, dash = [], alpha = 1, cap = "round" }) {
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.lineCap = cap;
  ctx.lineJoin = "round";
  ctx.setLineDash(dash);
  ctx.beginPath();
  points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
  ctx.stroke();
  ctx.restore();
}

function label(text, x, y, { font = `600 14px ${FONT_DATA}`, fill = C["--muted"], align = "center", halo = false } = {}) {
  ctx.font = font;
  ctx.textAlign = align;
  ctx.textBaseline = "middle";
  if (halo) {
    ctx.lineJoin = "round";
    ctx.lineWidth = 3;
    ctx.strokeStyle = C["--field"];
    ctx.strokeText(text, x, y);
  }
  ctx.fillStyle = fill;
  ctx.fillText(text, x, y);
}

function edgePoints(e) {
  const a = airport.nodes[e.from], b = airport.nodes[e.to];
  return [toScreen(a.x, a.y), toScreen(b.x, b.y)];
}

// --- static layout --------------------------------------------------------------

function drawApproachPath() {
  const rw = airport.runway;
  const thr = airport.nodes[rw.threshold], end = airport.nodes[rw.end];
  const len = Math.hypot(end.x - thr.x, end.y - thr.y);
  const ux = (end.x - thr.x) / len, uy = (end.y - thr.y) / len;
  const at = (d) => toScreen(thr.x - ux * d, thr.y - uy * d);
  line([at(0), at(airport.arrivals.entry_distance_m)], { color: C["--st-arr"], dash: [6, 8], alpha: 0.35 });
  for (const [d, text] of [[1500, "decision"], [5000, "landing clearance"]]) {
    const [x, y] = at(d);
    line([[x, y - 6], [x, y + 6]], { color: C["--st-arr"], width: 1.5, alpha: 0.6 });
    label(text, x, y - 14, { font: `500 11px ${FONT_DATA}`, fill: C["--st-arr"] });
  }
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
  ctx.restore();

  const [d1, d2] = rw.id.split("/");
  const font = `700 ${Math.max(14, Math.min(22, width * 0.6))}px ${FONT_DATA}`;
  label(d1, ax - width * 0.9 - 6, ay - width, { font, fill: C["--marking"] });
  label(d2, bx + width * 0.9 + 6, by, { font, fill: C["--marking"] });
}

function drawStopBar() {
  const hpId = airport.runway.holding_point;
  const hp = airport.nodes[hpId];
  const into = airport.edges.find((e) => e.kind === "taxiway" && e.to === hpId);
  if (!into) return;
  const other = airport.nodes[into.from];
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

function drawOneWayArrows() {
  ctx.fillStyle = C["--taxi-line"];
  for (const e of airport.edges) {
    if (!e.oneway || e.kind !== "taxiway") continue;
    const [[ax, ay], [bx, by]] = edgePoints(e);
    const len = Math.hypot(bx - ax, by - ay);
    if (len < 60) continue;
    const ang = Math.atan2(by - ay, bx - ax);
    for (const t of len > 220 ? [0.33, 0.66] : [0.5]) {
      ctx.save();
      ctx.translate(ax + (bx - ax) * t, ay + (by - ay) * t);
      ctx.rotate(ang);
      ctx.beginPath();
      ctx.moveTo(5, 0);
      ctx.lineTo(-3, -4);
      ctx.lineTo(-3, 4);
      ctx.closePath();
      ctx.fill();
      ctx.restore();
    }
  }
}

function drawLayout() {
  drawApproachPath();
  for (const b of airport.buildings || []) {
    const [x1, y1] = toScreen(b.x1, b.y1), [x2, y2] = toScreen(b.x2, b.y2);
    ctx.fillStyle = "#26343e";
    ctx.fillRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    label(b.name, (x1 + x2) / 2, (y1 + y2) / 2, { font: `500 13px ${FONT_DATA}` });
  }

  const pave = Math.max(5, TAXIWAY_WIDTH_M * view.scale);
  for (const e of airport.edges) {
    if (e.kind !== "runway") line(edgePoints(e), { color: C["--pavement"], width: pave });
  }

  const pad = Math.max(16, STAND_PAD_M * view.scale);
  for (const [id, n] of Object.entries(airport.nodes)) {
    if (!STAND_TYPES.includes(n.type)) continue;
    const [x, y] = toScreen(n.x, n.y);
    ctx.fillStyle = C["--pavement"];
    ctx.fillRect(x - pad / 2, y - pad / 2, pad, pad);
    if (n.type === "parking") {
      ctx.strokeStyle = C["--taxi-line"];
      ctx.lineWidth = 1;
      ctx.strokeRect(x - pad / 2 + 2, y - pad / 2 + 2, pad - 4, pad - 4);
      label(id, x, y + pad / 2 + 12);
    } else {
      label(id, x + pad / 2 + 12, y);
    }
  }

  drawRunway();
  for (const e of airport.edges) {
    if (e.kind !== "runway") line(edgePoints(e), { color: C["--taxi-line"], width: 1.3 });
  }
  drawOneWayArrows();
  drawStopBar();

  for (const [id, n] of Object.entries(airport.nodes)) {
    if (n.type !== "taxiway") continue;
    const [x, y] = toScreen(n.x, n.y);
    label(id, x + 4, y - pave / 2 - 9, { font: `500 11px ${FONT_DATA}`, fill: "rgba(127,144,155,.75)", align: "left" });
  }
}

// --- dynamic layers ---------------------------------------------------------------

function drawReservations() {
  const byCs = Object.fromEntries(snap.aircraft.map((a) => [a.callsign, a]));
  const pad = Math.max(16, STAND_PAD_M * view.scale);
  for (const [node, cs] of Object.entries(snap.reservations || {})) {
    const n = airport.nodes[node];
    const owner = byCs[cs];
    if (!n || !owner) continue;
    const [x, y] = toScreen(n.x, n.y);
    if (STAND_TYPES.includes(n.type)) {
      if (owner.stand === node) continue;                 // simply parked there
      if (owner.dest_stand === node) {                    // assigned to an arrival or a tow
        line([[x - pad / 2, y - pad / 2], [x + pad / 2, y - pad / 2], [x + pad / 2, y + pad / 2],
              [x - pad / 2, y + pad / 2], [x - pad / 2, y - pad / 2]], { color: colorOf(owner), width: 1.5, dash: [4, 3] });
        label(cs, x, y, { font: `600 12px ${FONT_DATA}`, fill: colorOf(owner), halo: true });
      }
      continue;
    }
    ctx.strokeStyle = colorOf(owner);
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, 8, 0, Math.PI * 2);
    ctx.stroke();
  }
  ctx.setLineDash([3, 3]);
  ctx.strokeStyle = C["--stop-bar"];
  ctx.lineWidth = 1.5;
  for (const a of snap.aircraft) {
    const n = a.waiting_for && airport.nodes[a.waiting_for];
    if (!n) continue;
    const [x, y] = toScreen(n.x, n.y);
    ctx.beginPath();
    ctx.arc(x, y, 13, 0, Math.PI * 2);
    ctx.stroke();
  }
  ctx.setLineDash([]);
}

function drawRemainingRoute(a) {
  if (!["PUSHBACK", "TAXIING", "TAXI_IN", "TOWING"].includes(a.state) || a.route.length < 2) return;
  let acc = 0;
  const pts = [toScreen(a.x, a.y)];
  for (let i = 1; i < a.route.length; i++) {
    const p = airport.nodes[a.route[i - 1]], q = airport.nodes[a.route[i]];
    acc += Math.hypot(q.x - p.x, q.y - p.y);
    if (acc > a.s + 0.5) pts.push(toScreen(q.x, q.y));
  }
  if (pts.length > 1) line(pts, { color: colorOf(a), width: 2, dash: [2, 5], alpha: 0.45 });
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
  line([[x + 6, y - 6], [lx - 2, ly + 8]], { color: fill, alpha: 0.6 });
  label(a.callsign, lx, ly, { font: `700 15px ${FONT_DATA}`, fill, align: "left", halo: true });
  label(dataLine(a), lx, ly + 14, { font: `500 13px ${FONT_DATA}`, fill, align: "left", halo: true });
}

function dataLine(a) {
  const phase = phaseOf(a).label;
  if (a.state === "APPROACH") return `${phase} ${km(a.dist_m)} ${a.alt_ft} ft`;
  if (a.alt_ft > 0) return `${phase} ${a.gs_kt} kt ${a.alt_ft} ft`;
  return a.gs_kt > 0 ? `${phase} ${a.gs_kt} kt` : phase;
}

// Aircraft outside the visible area get a marker on the border, pointing at them.
function drawOffscreen(a) {
  const w = canvas.clientWidth, h = canvas.clientHeight, m = 18;
  const [x, y] = toScreen(a.x, a.y);
  if (x >= 0 && x <= w && y >= 0 && y <= h) return false;
  const cx = Math.min(w - m, Math.max(m, x)), cy = Math.min(h - m, Math.max(m + 30, y));
  const ang = Math.atan2(y - cy, x - cx);
  const fill = colorOf(a);
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(ang);
  ctx.beginPath();
  ctx.moveTo(9, 0);
  ctx.lineTo(-5, -6);
  ctx.lineTo(-5, 6);
  ctx.closePath();
  ctx.fillStyle = fill;
  ctx.fill();
  ctx.restore();
  const dist = a.state === "APPROACH" ? ` ${km(a.dist_m)}`
    : ["AIRBORNE", "GO_AROUND"].includes(a.state) ? ` ${km(Math.hypot(a.x, a.y))}` : "";
  const left = cx < w / 2;
  label(`${a.callsign}${dist}`, cx + (left ? 14 : -14), cy, { font: `600 13px ${FONT_DATA}`, fill, align: left ? "left" : "right", halo: true });
  return true;
}

function draw() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  ctx.fillStyle = C["--field"];
  ctx.fillRect(0, 0, w, h);
  if (!airport) return;
  drawLayout();
  if (!snap) return;
  drawReservations();
  const visible = snap.aircraft.filter((a) => a.state !== "HOLDING");
  for (const a of visible) drawRemainingRoute(a);
  const airborne = (a) => ["AIRBORNE", "APPROACH", "GO_AROUND"].includes(a.state);
  for (const a of [...visible].sort((p, q) => airborne(p) - airborne(q))) {
    if (!drawOffscreen(a)) drawAircraft(a);
  }
}

// --- panel ------------------------------------------------------------------

const fmtClock = (t) => `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(Math.floor(t % 60)).padStart(2, "0")}`;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "dataset") Object.assign(node.dataset, v);
    else if (k === "style") node.style.cssText = v;
    else node[k] = v;
  }
  node.append(...children);
  return node;
}

function send(cmd) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(cmd));
}

let lastQueueKey = null, lastEventId = 0;
const rows = new Map();     // callsign -> { tr, phase, gs, alt, act, actKey }
const pending = new Set();  // callsigns with a Depart/Tow command sent and not yet answered

function actionButtons(a) {
  return [
    el("button", { className: "start", type: "button", textContent: "Depart",
                   title: "Request pushback and departure",
                   dataset: { action: "start", callsign: a.callsign } }),
    el("button", { className: "tow", type: "button", textContent: "Tow",
                   dataset: { action: "tow", callsign: a.callsign } }),
  ];
}

function freeStands(kind) {
  const held = snap.reservations || {};
  return Object.entries(airport.nodes).filter(([id, n]) => n.type === kind && !(id in held)).map(([id]) => id);
}

// Buttons are rebuilt only when the row changes kind; their enabled state is refreshed every snapshot,
// so a refused command or a stand freeing up elsewhere is reflected right away.
function updateActions(r, a) {
  const [depart, tow] = r.act.children;
  if (!depart) return;
  const busy = pending.has(a.callsign);
  const kind = a.stand_type === "gate" ? "parking" : "gate";
  const free = freeStands(kind).length > 0;
  depart.disabled = busy;
  tow.disabled = busy || !free;
  tow.title = free ? `Tow to the nearest free ${kind} stand` : `No free ${kind} stand right now`;
}

function renderTraffic() {
  const tbody = $("traffic");
  const list = snap.aircraft.filter((a) => !INBOUND.includes(a.state));
  const present = new Set();
  for (const a of list) {
    present.add(a.callsign);
    let r = rows.get(a.callsign);
    if (!r) {
      r = { phase: el("td"), gs: el("td", { className: "num" }), alt: el("td", { className: "num" }),
            act: el("td", { className: "act" }), actKey: "" };
      r.tr = el("tr", {}, el("td", { className: "cs", textContent: a.callsign }), r.phase, r.gs, r.alt, r.act);
      rows.set(a.callsign, r);
      tbody.append(r.tr);
    }
    const atStand = a.state === "PARKED" || a.state === "START_PENDING";
    let phase = phaseOf(a).label;
    if (atStand) phase += `, ${a.stand}`;
    if (a.dest_stand) phase += ` to ${a.dest_stand}`;
    r.phase.textContent = phase;
    r.gs.textContent = a.gs_kt;
    r.alt.textContent = a.alt_ft;
    r.tr.style.color = colorOf(a);

    const key = a.state === "PARKED" ? `parked-${a.stand_type}` : "";
    if (key !== r.actKey) {
      r.actKey = key;
      r.act.replaceChildren(...(key ? actionButtons(a) : []));
    }
    if (a.state !== "PARKED") pending.delete(a.callsign);
    updateActions(r, a);
  }
  for (const [cs, r] of rows) {
    if (!present.has(cs)) { r.tr.remove(); rows.delete(cs); pending.delete(cs); }
  }
  const empty = tbody.querySelector("tr.empty");
  if (!list.length && !empty) {
    tbody.append(el("tr", { className: "empty" }, el("td", { colSpan: 5, textContent: "Nothing on the ground. Add an aircraft or an arrival." })));
  } else if (list.length && empty) {
    empty.remove();
  }
  $("start-all-btn").disabled = !snap.aircraft.some((a) => a.state === "PARKED");
}

function renderInbound() {
  const rw = snap.runway;
  const inbound = snap.aircraft.filter((a) => INBOUND.includes(a.state));
  const holdingNow = inbound.filter((a) => a.state === "HOLDING").length;
  const cnt = $("holding-count");
  cnt.textContent = `holding ${holdingNow}/${rw.holding_capacity}`;
  cnt.classList.toggle("full", holdingNow >= rw.holding_capacity);

  // final approach closest first, then the holding stack in tower order
  const order = (a) => a.state === "HOLDING" ? 1e9 + rw.holding.indexOf(a.callsign) : (a.dist_m ?? 5e8);
  const items = inbound.sort((p, q) => order(p) - order(q)).map((a) => {
    let text;
    if (a.state === "HOLDING") text = a.dest_stand ? `holding, stand ${a.dest_stand}` : "holding, no stand free";
    else if (a.state === "GO_AROUND") text = `go-around, keeps ${a.dest_stand}`;
    else text = `final ${km(a.dist_m)}, ${a.clearance === "CLEARED_TO_LAND" ? "cleared to land" : `ETA ${a.eta_s}s`}, to ${a.dest_stand}`;
    return el("li", { style: `color:${colorOf(a)}` }, el("span", { className: "cs", textContent: a.callsign }), el("span", { textContent: text }));
  });
  $("inbound").replaceChildren(...(items.length ? items : [el("li", { className: "empty", textContent: "No inbound traffic." })]));
  $("arrival-btn").disabled = holdingNow >= rw.holding_capacity;
}

function renderStandOptions() {
  const held = snap.reservations || {};
  for (const opt of $("spawn-stand").querySelectorAll("option[value]:not([value=''])")) {
    const holder = held[opt.value];
    opt.disabled = !!holder;
    opt.textContent = holder ? `${opt.value} (${holder})` : opt.value;
  }
}

function renderPanel() {
  $("sim-clock").textContent = `T+ ${fmtClock(snap.t)}`;

  const rw = snap.runway;
  $("runway-strip").classList.toggle("busy", !!rw.occupied_by);
  $("rwy-status").textContent = rw.occupied_by ? `${rw.occupied_by} ${rw.use || "on runway"}` : "Runway free";

  const qKey = rw.queue.join(",");
  if (qKey !== lastQueueKey) {
    lastQueueKey = qKey;
    $("queue").replaceChildren(...(rw.queue.length
      ? rw.queue.map((cs) => el("li", { textContent: cs }))
      : [el("li", { className: "empty", textContent: "No one waiting." })]));
  }

  renderInbound();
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

function showFeedback(text, isError, where = "feedback") {
  const fb = $(where);
  fb.classList.toggle("error", isError);
  fb.textContent = text;
}

// --- connection -------------------------------------------------------------

let ws = null, retryMs = 1000;

function setLink(up, text) {
  $("link").classList.toggle("up", up);
  $("link-text").textContent = text;
  for (const id of ["spawn-btn", "arrival-btn"]) $(id).disabled = !up;
}

function onAirport(msg) {
  airport = msg;
  $("airport-name").textContent = msg.name;
  const groups = { gate: el("optgroup", { label: "Gates (terminal)" }), parking: el("optgroup", { label: "Parking (remote)" }) };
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
  const where = ["start", "tow", "start_all"].includes(msg.command) ? "ground-feedback" : "feedback";
  if (msg.callsign) pending.delete(msg.callsign);
  if (snap) renderTraffic();                       // re-enable the row's buttons without waiting for a tick
  if (!msg.ok) return showFeedback(msg.callsign ? `${msg.callsign}: ${msg.error}` : msg.error, true, where);
  const text = {
    spawn: () => `${msg.callsign} parked at ${msg.stand}.`,
    arrival: () => msg.stand ? `${msg.callsign} inbound, stand ${msg.stand}.` : `${msg.callsign} inbound, holding until a stand frees up.`,
    start: () => `${msg.callsign} asked to depart.`,
    tow: () => `${msg.callsign} will be towed to ${msg.stand}.`,
    start_all: () => (msg.started.length ? `Departing: ${msg.started.join(", ")}.` : "No parked aircraft."),
  }[msg.command];
  if (text) showFeedback(text(), false, where);
  if (msg.command === "spawn") $("spawn-callsign").value = "";
}

function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { retryMs = 1000; pending.clear(); setLink(true, "Connected"); };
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
$("arrival-btn").addEventListener("click", () => send({ type: "arrival" }));
$("start-all-btn").addEventListener("click", () => send({ type: "start_all" }));
$("traffic").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-action]");
  if (!btn) return;
  pending.add(btn.dataset.callsign);
  for (const b of btn.parentElement.querySelectorAll("button")) b.disabled = true;
  send({ type: btn.dataset.action, callsign: btn.dataset.callsign });
});

$("legend").replaceChildren(
  ...LEGEND.map(([c, text]) => el("li", {}, el("i", { style: `background:${C[c]}` }), text)),
  el("li", {}, el("i", { className: "ring" }), "Reserved"),
  el("li", {}, el("i", { className: "ring blocked" }), "Requested, busy"),
);

new ResizeObserver(resize).observe(canvas);
if (document.fonts) document.fonts.ready.then(requestDraw);
setLink(false, "Connecting");
connect();
