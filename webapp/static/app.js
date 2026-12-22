/* AlgoTrade dashboard (vanilla JS, no build step). Signals only: nothing here places orders. */
"use strict";

// ---------- helpers ----------
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isNum = (v) => v !== null && v !== undefined && v !== "" && !Number.isNaN(Number(v));
const fmt = (v, d = 2) => (isNum(v) ? Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "–");
const fmt0 = (v) => fmt(v, 0);
const rupee = (v) => (isNum(v) ? (Number(v) < -0.5 ? "−₹" : "₹") + Math.abs(Number(v)).toLocaleString("en-IN", { maximumFractionDigits: 0 }) : "–");
const signedRupee = (v) => (isNum(v) && Number(v) > 0.5 ? "+" : "") + rupee(v);
const pct = (v, d = 1) => (isNum(v) ? (v > 0 ? "+" : "") + Number(v).toFixed(d) + "%" : "–");
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const timeIST = (iso) => (iso ? String(iso).slice(11, 16) : "");
const ago = (iso) => {
  if (!iso) return "";
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
};

// On the Mac itself the page is on localhost; on a phone it is on the Mac's address (webapp/phone.py)
const ON_MAC = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
const TOUCH = matchMedia("(pointer: coarse)").matches;
const alt = (wide, short) => `<span class="wide">${wide}</span><span class="short">${short}</span>`;   // computer / phone wording

async function api(path, opts = {}) {
  const { timeout, ...rest } = opts;
  const stop = timeout ? new AbortController() : null, timer = stop && setTimeout(() => stop.abort(), timeout);
  let r;
  try { r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...(stop ? { signal: stop.signal } : {}), ...rest }); }
  finally { clearTimeout(timer); }
  if (r.status === 401 && !ON_MAC) { location.reload(); throw new Error("This phone is no longer connected."); }   // shows the code page
  let body = null;
  try { body = await r.json(); } catch (_) { /* empty */ }
  if (!r.ok) throw new Error((body && body.detail) || r.statusText);
  return body;
}

function toast(msg, kind = "", ms = 4500) {
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.innerHTML = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), ms);
}

const GRADE = { A: "Strong", B: "Good", C: "Moderate", "-": "Weak" };
const gradeCls = (g) => (g === "A" || g === "B" || g === "C" ? g : "N");
const gradeBadge = (g) => `<span class="grade ${gradeCls(g)}" title="${esc(GRADE[g] || "Weak")} evidence">${g && g !== "-" ? g + " · " : ""}${GRADE[g] || "Weak"}</span>`;

// ---------- state ----------
const S = {
  tab: null, status: null, plan: null, live: null, logs: [], glossary: null, health: null,
  f: { seg: "top", dir: "both", grades: new Set(["A", "B", "C"]), q: "", sort: "strength", view: "cards", liquid: false },
  shown: 24, tableShown: 200, sortCol: null, sortAsc: false, logF: { levels: new Set(["INFO", "WARNING", "ERROR", "SIGNAL"]), q: "", src: "all", pause: false },
  alertsSeen: null, unseen: 0, liveKey: "", logsKey: "", scanQ: "",
};
const BASE_TITLE = document.title;

// ---------- tabs ----------
const MORE_TABS = ["commodities", "track", "logs", "health"];     // behind "More" in the phone's bottom menu
function switchTab(name) {
  if (S.tab && S.tab !== name) window.scrollTo(0, 0);
  S.tab = name;
  $("#tab-more").classList.toggle("active", MORE_TABS.includes(name));
  if (name === "live") { S.unseen = 0; updateTitle(); }
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  if (location.hash !== "#" + name) history.replaceState(history.state, "", "#" + name);
  ({ live: () => { loadLive(); if (!S.earlyTest) loadEarlyTest(); }, plan: loadPlan, commodities: loadPlan,
     paper: () => { S.paperKey = null; loadPaper(); loadPaperTest(); if (!S.alertTest) api("/api/alert-test").then((a) => { S.alertTest = a; }).catch(() => {}); },
     track: () => { loadPlan(); loadAlertTest(); loadEarlyTest(); }, strategies: loadStrategies, logs: loadLogs, health: renderHealth })[name]?.();
}

// ---------- top bar ----------
function pill(el, cls, html) { el.className = "pill " + cls + (el.tagName === "BUTTON" ? " clickable" : ""); el.innerHTML = `<span class="dot"></span>${html}`; }

function renderTop() {
  const st = S.status;
  if (!st) return;
  $("#clock").textContent = "IST " + st.now.slice(11, 16);
  pill($("#pill-market"), st.market_open ? "ok" : "", st.market_open ? "Market open" : "Market closed");
  const c = st.collector || {};
  let ctext = alt("Collector stopped · click to start", "Stopped · tap to start"), ccls = "bad";
  if (c.running) {
    ccls = "ok";
    if (st.market_open) {
      const live = c.symbols_live ?? 0;
      ctext = c.updated ? alt(`Watching ${live}/${c.symbols ?? "?"} live · ${c.feed_ok ? "streaming" : "polling"}`, `${live}/${c.symbols ?? "?"} live`) : alt("Collector starting…", "Starting…");
      if (c.updated && live === 0) ccls = "warn";
    } else ctext = alt("Collector running", "Running");
  }
  pill($("#pill-collector"), ccls, ctext);
  const set = st.settings || {};
  const comTab = $('#tabs button[data-tab="commodities"]');
  if (comTab) {
    [comTab, $('#dlg-more [data-tab="commodities"]')].forEach((b) => b.classList.toggle("hidden", !set.commodities));
    if (!set.commodities && S.tab === "commodities") switchTab("plan");
  }
  const p = st.plan || {};
  if (p.running) pill($("#pill-plan"), "busy", `Building plan ${p.total ? Math.round((100 * (p.done || 0)) / p.total) + "%" : "…"}`);
  else if (p.state === "failed" || p.state === "stopped") pill($("#pill-plan"), "bad", "Plan build failed");
  else if (p.plan_date) pill($("#pill-plan"), "ok", alt(`Plan for ${esc(p.plan_date)}`, `Plan ${esc(shortDate(p.plan_date))}`));
  else pill($("#pill-plan"), "", "No plan yet");
}

async function pollStatus() {
  try {
    const prev = S.status;
    S.status = await api("/api/status", { timeout: 8000 });
    S.pollFails = 0; $("#offline").classList.add("hidden");
    renderTop();
    const p = S.status.plan || {}, pp = (prev && prev.plan) || {};
    if (pp.running && !p.running) toast(p.state === "done" ? "✅ " + esc(p.message) : "⚠️ " + esc(p.message), p.state === "done" ? "ok" : "err");
    // a new plan (from the Build button, the collector after the close, or a rebuild after Settings): load it
    if (S.plan && p.built_at && p.built_at !== S.plan.built_at) loadPlan(true);
    else if (pp.running && !p.running && S.tab === "plan") renderPlanHero();
    if (pp.running && !p.running && S.tab === "strategies") loadStrategies();
    if (S.tab === "plan" && p.running) renderPlanHero();
    checkAlerts(S.status.alerts);
    checkEarly(S.status.early);
    checkPaper(S.status.paper);
  } catch (e) {
    pill($("#pill-collector"), "bad", alt("Dashboard server not reachable", "Not reachable"));
    S.pollFails = (S.pollFails || 0) + 1;
    if (S.pollFails >= 2) {       // prices on the page are getting old: say so, wherever the page is scrolled
      const at = S.status ? ` What you see is from ${timeIST(S.status.now)} IST.` : "";
      $("#offline").innerHTML = ON_MAC ? `⚠️ <b>The dashboard has stopped.</b>${at} Start it again with <code>./start.sh</code>.`
        : `⚠️ <b>Can't reach your Mac.</b>${at} Check that the Mac is awake, AlgoTrade is running on it, and this phone is on the same Wi-Fi.`;
      $("#offline").classList.remove("hidden");
    }
  }
}

// ---------- new-alert notifications (toast, sound, tab title, desktop) ----------
let audioCtx = null;
// Browsers allow sound only after a tap or click, and phones pause it whenever the page goes to the background
["pointerdown", "touchend", "click"].forEach((ev) => document.addEventListener(ev, () => {
  try {
    if (!audioCtx && window.AudioContext) audioCtx = new AudioContext();
    if (audioCtx && audioCtx.state !== "running") audioCtx.resume().catch(() => {});
  } catch (_) { /* no audio */ }
}, { passive: true }));
// Desktop notifications: browsers allow them only on localhost or https, and phones don't show them from a page
const CAN_NOTIFY = "Notification" in window && window.isSecureContext && !/Android|iPhone|iPad/i.test(navigator.userAgent);
const pref = (k, def = "1") => (localStorage.getItem(k) ?? def) === "1";
function beep() {
  if (!pref("alertSound") || !audioCtx) return;
  try {
    [0, 0.25].forEach((dt) => {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain(), t = audioCtx.currentTime + dt;
      o.frequency.value = 880; o.connect(g); g.connect(audioCtx.destination);
      g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.25, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.2);
      o.start(t); o.stop(t + 0.22);
    });
  } catch (_) { /* audio blocked */ }
}
function desktopNotify(title, body, tab = "live", sticky = false) {
  if (!CAN_NOTIFY || Notification.permission !== "granted" || !pref("alertDesktop")) return;
  try {
    const n = new Notification(title, { body, tag: "algotrade-" + Date.now(), requireInteraction: sticky });
    n.onclick = () => { window.focus(); switchTab(tab); n.close(); };
  } catch (_) { /* not allowed */ }
}
function toggleSound() { localStorage.setItem("alertSound", pref("alertSound") ? "0" : "1"); if (pref("alertSound")) beep(); }
async function toggleDesktop() {
  if (Notification.permission === "granted") { localStorage.setItem("alertDesktop", pref("alertDesktop") ? "0" : "1"); return; }
  if (Notification.permission === "denied") { toast("Notifications are blocked for this page in your browser settings.", "err"); return; }
  const r = await Notification.requestPermission();
  if (r === "granted") { localStorage.setItem("alertDesktop", "1"); desktopNotify("AlgoTrade", "Desktop alerts are on. You'll get one for every new alert and paper trade."); }
}
function updateTitle() { const n = S.unseen + (S.paperUnseen || 0); document.title = (n ? `(${n}) ` : "") + BASE_TITLE; }
function checkAlerts(al) {
  if (!al) return;
  const n = al.today || 0;
  if (S.alertsSeen === null) { S.alertsSeen = n; return; }      // first poll: don't announce earlier alerts
  if (n > S.alertsSeen) {
    const a = al.last || {}, msg = `${a.action || "New alert"} ${a.trading_symbol || a.underlying || ""}${isNum(a.entry) ? " near ₹" + fmt(a.entry) : ""}`;
    toast(`🔔 <b>${esc(msg)}</b> <button class="btn small" data-goto="live">Open</button>`, "ok");
    beep(); desktopNotify("AlgoTrade: new trade alert", msg);
    if (S.tab !== "live" || document.hidden) { S.unseen += n - S.alertsSeen; updateTitle(); }
    if (S.tab === "live") loadLive(true);
  }
  S.alertsSeen = n;
}
function checkEarly(e) {
  if (!e || !e.session) return;
  const fl = e.flagged || [];
  if (S.earlySession !== e.session) { S.earlySession = e.session; S.earlySeen = new Set(fl.map((f) => f.symbol)); return; }   // don't announce earlier ones
  const fresh = fl.filter((f) => !S.earlySeen.has(f.symbol));
  fresh.forEach((f) => {
    S.earlySeen.add(f.symbol);
    const msg = `${f.symbol} ${f.dir === "UP" ? "up" : "down"} ${pct(f.chg)} · score ${f.score}`;
    toast(`🚀 <b>Early mover: ${esc(msg)}</b> · in play, not a buy/sell signal <button class="btn small" data-goto="live">Open</button>`, "ok");
    desktopNotify("AlgoTrade: early mover", msg + ((f.why || []).length ? " · " + f.why.join("; ") : ""));
  });
  if (fresh.length) { beep(); if (S.tab === "live") renderPrices(); }
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  if (S.status) { pollStatus(); if (S.tab === "live") loadLive(); if (S.tab === "paper") loadPaper(); }    // back from the background: no old prices
  S.paperUnseen = 0;
  if (S.tab === "live") S.unseen = 0;
  updateTitle();
});

// ---------- plan: items ----------
function fnoItem(r) {
  const bull = r.score >= 0;
  const noEdge = r.bias === "No clear edge";
  return {
    kind: "fno", sym: r.underlying, type: r.is_index ? "Index" : "F&O stock", bull, grade: r.grade, score: r.score, close: r.close,
    entry: bull ? r.buy_ce_above : r.buy_pe_below, stop: bull ? r.ce_exit_if_below : r.pe_exit_if_above, target: bull ? r.ce_spot_target : r.pe_spot_target,
    head: noEdge ? `No clear edge · watch <b>${fmt(r.buy_ce_above)}</b> / <b>${fmt(r.buy_pe_below)}</b>` :
      `Buy <b>${bull ? "CE (call)" : "PE (put)"}</b> if it ${bull ? "goes above" : "falls below"} <b>${fmt(bull ? r.buy_ce_above : r.buy_pe_below)}</b>`,
    chips: [trendChip(r.trend), rsiChip(r.rsi), isNum(r.pcr) ? `<span class="chip b">PCR ${fmt(r.pcr)}</span>` : "",
      r.futures_buildup ? `<span class="chip ${/Long buildup|Short covering/.test(r.futures_buildup) ? "g" : "r"}">${esc(r.futures_buildup)}</span>` : "",
      isNum(r.est_lot_cost) ? `<span class="chip">1 lot ≈ ${rupee(r.est_lot_cost)}</span>` : ""],
    reasons: r.reasons, spark: r.spark, watch: noEdge, raw: r,
  };
}

function shareItem(r) {
  const a = String(r.action || "");
  const watch = a.startsWith("Watch");
  const bull = a.replace("Watch: ", "").startsWith("BUY");
  const liquid = !r.low_liquidity && !r.penny;
  const verb = bull ? "Buy" : r.t2t ? "Avoid (bearish)" : "Sell (intraday)";
  return {
    kind: "share", sym: r.symbol, type: r.type === "ETF" ? "ETF" : r.sme ? "SME stock" : "Stock", bull, grade: r.grade, score: r.score, close: r.close,
    entry: r.entry, stop: r.stop_loss, target: r.target, liquid,
    head: `${watch ? "Watch: " : ""}<b>${verb}</b> ${bull ? "above" : "below"} <b>${fmt(r.entry)}</b>${r.t2t && !bull ? "" : ` · ${fmt0(r.qty)} shares`}`,
    chips: [trendChip(r.trend), rsiChip(r.rsi), r.type === "ETF" ? `<span class="chip p">ETF</span>` : "",
      r.in_fno === "yes" ? `<span class="chip b">F&O</span>` : "",
      r.low_liquidity ? `<span class="chip a" title="Average daily traded value is low: orders may fill at worse prices">💧 Thin ${isNum(r.turnover_cr) ? "₹" + fmt(r.turnover_cr, 1) + " cr/day" : ""}</span>` : "",
      r.penny ? `<span class="chip a" title="Price under ₹${esc((S.plan && S.plan.settings.min_price) || 20)}: erratic moves">Penny</span>` : "",
      r.t2t ? `<span class="chip a" title="Trade-for-trade (series ${esc(r.series)}): delivery only, no intraday selling or shorting">T2T · delivery only</span>` : "",
      r.sme ? `<span class="chip p" title="NSE Emerge SME stock: trades in lots of ${esc(r.lot)}">SME · lot ${fmt0(r.lot)}</span>` : "",
      `<span class="chip">Risk ${rupee(r.risk_rupees)}</span>`],
    reasons: r.reasons, spark: r.spark, watch, raw: r,
  };
}

function comItem(r) {
  const bull = r.score >= 0;
  return {
    kind: "com", sym: r.commodity, type: "MCX", bull, grade: r.grade, score: r.score, close: r.close,
    entry: bull ? r.buy_above : r.sell_below, stop: bull ? r.buy_exit_below : r.sell_exit_above, target: bull ? r.buy_target : r.sell_target,
    head: `${r.bias === "No clear edge" ? "Watch: " : ""}<b>${bull ? "Buy" : "Sell"}</b> ${esc(r.contract)} ${bull ? "above" : "below"} <b>${fmt(bull ? r.buy_above : r.sell_below)}</b>`,
    chips: [trendChip(r.trend), rsiChip(r.rsi), r.oi_buildup ? `<span class="chip">${esc(r.oi_buildup)}</span>` : "", `<span class="chip">Lot ${esc(r.lot_size)}</span>`],
    reasons: r.reasons, spark: [], watch: r.bias === "No clear edge", raw: r,
  };
}

const trendChip = (t) => { if (!t) return ""; const d = String(t).split(" ")[0]; return `<span class="chip ${d === "UP" ? "g" : d === "DOWN" ? "r" : ""}">Trend ${esc(String(t).replace(" / wk ", " · wk "))}</span>`; };
const rsiChip = (v) => (isNum(v) ? `<span class="chip ${v >= 70 ? "a" : v <= 30 ? "a" : ""}">RSI ${fmt0(v)}</span>` : "");

function splitReasons(text, bull) {
  const plus = [], minus = [], notes = [];
  String(text || "").split("\n").forEach((l) => {
    l = l.trim();
    if (l.startsWith("+ ")) plus.push(cap(l.slice(2)));
    else if (l.startsWith("− ")) minus.push(cap(l.slice(2)));
    else if (l.startsWith("• ")) notes.push(cap(l.slice(2)));
  });
  return bull ? { why: plus, risk: minus, notes } : { why: minus, risk: plus, notes };
}

function sparkSVG(vals, w = 120, h = 34) {
  if (!vals || vals.length < 2) return "";
  const lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const pts = vals.map((v, i) => `${((i / (vals.length - 1)) * w).toFixed(1)},${(h - 2 - ((v - lo) / span) * (h - 4)).toFixed(1)}`).join(" ");
  const col = vals[vals.length - 1] >= vals[0] ? "#22c55e" : "#f05252";
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline fill="none" stroke="${col}" stroke-width="1.6" points="${pts}"/></svg>`;
}

function ladder(it) {
  const xs = [it.stop, it.entry, it.target, it.close].filter(isNum).map(Number);
  if (xs.length < 3) return "";
  const lo = Math.min(...xs), hi = Math.max(...xs), span = hi - lo || 1;
  const pos = (v) => (((v - lo) / span) * 100).toFixed(1) + "%";
  const grad = it.bull ? "" : "style=\"background:linear-gradient(90deg,var(--green),var(--panel2) 40%,var(--panel2) 60%,var(--red))\"";
  return `<div class="ladder" title="stop · entry · target · last close">
    <div class="track" ${grad}></div>
    <div class="mk" style="left:${pos(it.stop)}"></div><div class="mk e" style="left:${pos(it.entry)}"></div>
    <div class="mk" style="left:${pos(it.target)}"></div>${isNum(it.close) ? `<div class="mk c" style="left:${pos(it.close)}" title="last close ${fmt(it.close)}"></div>` : ""}</div>`;
}

function cardHTML(it) {
  const r = splitReasons(it.reasons, it.bull);
  const sc = Math.min(100, Math.abs(it.score || 0));
  return `<div class="card ${it.watch ? "" : it.bull ? "bull" : "bear"}" data-sym="${esc(it.sym)}" data-kind="${it.kind}" tabindex="0">
    <div class="card-head"><div><div class="sym">${esc(it.sym)}</div><div class="sub">${esc(it.type)} · closed ${fmt(it.close)}</div></div>
      <div style="text-align:right">${gradeBadge(it.grade)}<div style="margin-top:6px">${sparkSVG(it.spark)}</div></div></div>
    <div class="action">${it.bull ? "📈" : "📉"} ${it.head}</div>
    <div class="levels"><div class="lv e"><div class="k">Entry</div><div class="v num">${fmt(it.entry)}</div></div>
      <div class="lv s"><div class="k">Stop-loss</div><div class="v num">${fmt(it.stop)}</div></div>
      <div class="lv t"><div class="k">Target</div><div class="v num">${fmt(it.target)}</div></div></div>
    ${ladder(it)}
    <div class="chips">${it.chips.filter(Boolean).join("")}</div>
    ${r.why.length ? `<ul class="why">${r.why.slice(0, 2).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    <div class="card-foot"><div class="score">Score <div class="bar"><i style="width:${sc}%;background:${it.bull ? "var(--green)" : "var(--red)"}"></i></div> ${isNum(it.score) ? (it.score > 0 ? "+" : "") + fmt0(it.score) : ""}</div>
      <span>Details →</span></div></div>`;
}

// ---------- plan view ----------
async function loadPlan(force) {
  if (!S.plan || force) {
    if (!S.plan) $("#view-plan").innerHTML = `<div class="skeleton"></div>`;
    try { S.plan = await api("/api/plan"); } catch (e) { $("#view-plan").innerHTML = `<div class="panel empty">Could not load the plan: ${esc(e.message)}</div>`; return; }
  }
  if (S.tab === "plan") renderPlan();
  if (S.tab === "commodities") renderCommodities();
  if (S.tab === "track") renderTrack();
}

function moodGauge(m) {
  if (!m || !isNum(m.value)) return `<div class="muted">Market mood appears after the first plan build.</div>`;
  const v = Number(m.value), ang = Math.PI * (1 - v / 100);
  const x = 90 + 70 * Math.cos(ang), y = 90 - 70 * Math.sin(ang);
  const col = v < 25 ? "#f05252" : v < 45 ? "#f5a524" : v <= 55 ? "#8b96b3" : v <= 75 ? "#4ade80" : "#22c55e";
  const comps = (m.components || []).map((c) => `<div class="comp"><span title="${esc(c.detail)}">${esc(c.component)}</span>
      <div class="bar"><i style="width:${Number(c.reading)}%;background:${Number(c.reading) >= 50 ? "var(--green)" : "var(--red)"}"></i></div><span class="num">${fmt0(c.reading)}</span></div>`).join("");
  return `<div class="gauge"><svg width="180" height="104" viewBox="0 0 180 104">
      <defs><linearGradient id="gg" x1="0" x2="1"><stop offset="0" stop-color="#f05252"/><stop offset=".5" stop-color="#8b96b3"/><stop offset="1" stop-color="#22c55e"/></linearGradient></defs>
      <path d="M20 90 A70 70 0 0 1 160 90" stroke="url(#gg)" stroke-width="14" fill="none" stroke-linecap="round" opacity=".9"/>
      <line x1="90" y1="90" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="white" stroke-width="3" stroke-linecap="round"/><circle cx="90" cy="90" r="5" fill="white"/>
      <text x="20" y="104" fill="#8b96b3" font-size="10">Fear</text><text x="138" y="104" fill="#8b96b3" font-size="10">Greed</text></svg>
    <div><div class="muted small">MARKET MOOD</div><div class="zone" style="color:${col}">${fmt0(v)} · ${esc(m.zone)}</div><div class="small" style="margin-top:4px">${esc(m.advice || "")}</div></div></div>
    <div style="margin-top:10px">${comps}</div>`;
}

function trackHeadline(track) {
  const t = (track || []).filter((x) => x.triggered > 0);
  if (!t.length) return null;
  const n = t.reduce((a, x) => a + x.triggered, 0);
  return { n, win: t.reduce((a, x) => a + x["win_rate_%"] * x.triggered, 0) / n, r: t.reduce((a, x) => a + x.avg_R * x.triggered, 0) / n };
}

const EXTRAS = [["include_etfs", "ETFs"], ["include_sme", "SME stocks"], ["include_bse_indices", "SENSEX & BANKEX options"], ["commodities", "MCX commodities"]];

function renderPlanHero() {
  const el = $("#plan-hero-right");
  if (!el || !S.plan) return;
  const P = S.plan, st = (S.status && S.status.plan) || {}, stats = (P.mood && P.mood.stats) || {}, u = P.universe || {};
  const th = trackHeadline(P.track);
  const stocks = P.shares.filter((r) => r.type !== "ETF");
  const setups = P.shares.filter((r) => !String(r.action).startsWith("Watch")).length;
  const notRated = (stats.too_short_history || 0) + (stats.stale || 0);
  const hid = P.hidden || {};
  const inListRaw = stats.stocks_in_list ?? stats.shares_in_list;
  const inList = isNum(inListRaw) ? inListRaw - (hid.stocks || 0) : inListRaw;     // minus what Settings now hides
  const fnoAll = isNum(stats.fno_underlyings) ? stats.fno_underlyings - (hid.fno || 0) : null;
  const on = EXTRAS.filter(([k]) => u[k]).map(([, l]) => l), off = EXTRAS.filter(([k]) => !u[k]).map(([, l]) => l);
  const skipGroups = stats.skips_by_reason || [];
  el.innerHTML = `<div class="panel-title"><h3>${P.plan_date ? `Plan for <b>${esc(P.plan_date)}</b>` : "No plan built yet"}</h3>
      <button class="btn primary" id="btn-build" ${st.running ? "disabled" : ""}>${st.running ? "Building…" : "↻ Build / refresh now"}</button></div>
    ${st.running ? `<div class="small">${esc(st.message || "")}</div><div class="progress"><i style="width:${st.total ? (100 * (st.done || 0)) / st.total : 3}%"></i></div>` : ""}
    ${!st.running && (st.state === "failed" || st.state === "stopped") ? `<div class="chip r" style="white-space:normal;margin-bottom:8px">⚠️ ${esc(st.message)}</div>` : ""}
    <div class="stats" style="margin-top:10px">
      <div class="stat" title="Every NSE index and stock that has options"><div class="k">F&O underlyings</div><div class="v">${P.fno.length}${fnoAll && fnoAll > P.fno.length ? ` <span class="muted small">of ${fmt0(fnoAll)}</span>` : ""}</div></div>
      <div class="stat" title="Every NSE stock in Groww's list gets a rating; illiquid and penny stocks are flagged, not dropped"><div class="k">NSE stocks rated</div><div class="v">${fmt0(stocks.length)}${isNum(inList) && inList > stocks.length ? ` <span class="muted small">of ${fmt0(inList)}</span>` : ""}</div></div>
      <div class="stat"><div class="k">With a setup</div><div class="v">${fmt0(setups)}</div></div>
      <div class="stat"><div class="k">Risk per trade</div><div class="v">${rupee(P.settings.risk_per_trade)}</div></div>
      ${th ? `<div class="stat" title="Same setups on the last ${P.backtest_days} trading days"><div class="k">Past win rate</div><div class="v">${fmt0(th.win)}%</div></div>
      <div class="stat"><div class="k">Avg per trade</div><div class="v ${th.r >= 0 ? "up" : "down"}">${th.r >= 0 ? "+" : ""}${fmt(th.r)}R</div></div>` : ""}
    </div>
    <div class="small" style="margin-top:10px">Covers <b>every NSE stock</b>${isNum(inList) ? ` (${fmt0(inList)} in Groww's list)` : ""} and <b>every NSE index and stock option</b>.
      ${stats.low_liquidity || stats.penny ? `Flagged, still listed: <b>${fmt0(stats.low_liquidity || 0)}</b> thinly traded, <b>${fmt0(stats.penny || 0)}</b> penny stocks (kept out of Top picks).` : ""}
      ${notRated ? `<b>${fmt0(notRated)}</b> can't be rated yet (recent listings or suspended).` : ""}
      ${on.length ? `Also included: ${on.join(", ")}.` : ""} ${off.length ? `<span class="muted">Off: ${off.join(", ")} (switch on in <a href="#" data-open="settings">⚙ Settings</a>).</span>` : ""}</div>
    ${skipGroups.length ? `<details style="margin-top:8px"><summary class="small" style="cursor:pointer">Which symbols aren't rated, and why?</summary>
      <div class="small" style="margin-top:6px">${skipGroups.slice(0, 10).map((g) => `<div style="margin:3px 0"><b>${fmt0(g.count)}</b> ${esc(g.reason)}${g.fno ? ` <span class="chip b">${g.fno} F&O</span>` : ""} <span class="muted">e.g. ${esc(g.examples.join(", "))}</span></div>`).join("")}
      <div class="muted" style="margin-top:4px">Search any symbol above the list to see its reason. More detail: 🩺 Health check → Create report.</div></div></details>` : ""}
    <div class="muted small" style="margin-top:10px">${P.built_at ? "Built " + esc(String(P.built_at).slice(0, 16).replace("T", " ")) + " IST · " : ""}${stats.downloaded ? `${fmt0(stats.downloaded)} symbols downloaded, ${fmt0(stats.analysed)} analysed` : ""}${stats.failed_download ? `, ${fmt0(stats.failed_download)} failed` : ""}.
      Levels are conditional: act only if price crosses the entry after 9:30 AM.</div>`;
  $("#btn-build").onclick = buildPlan;
}

async function buildPlan() {
  try {
    const r = await api("/api/plan/build", { method: "POST" });
    toast(r.started ? "Plan build started. This page updates by itself." : esc(r.message));
    await pollStatus(); renderPlanHero();
  } catch (e) { toast("Could not start: " + esc(e.message), "err"); }
}

function planItems() {
  const P = S.plan, f = S.f;
  const fno = P.fno.map(fnoItem), stocks = P.shares.filter((r) => r.type !== "ETF").map(shareItem), etfs = P.shares.filter((r) => r.type === "ETF").map(shareItem);
  return { fno, stocks, etfs, all: f.seg === "fno" ? fno : f.seg === "stocks" ? stocks : f.seg === "etfs" ? etfs : [] };
}

const SORTS = { strength: (it) => -Math.abs(it.score || 0), score: (it) => -(it.score || 0), name: (it) => it.sym, rsi: (it) => -(it.raw.rsi || 0) };
function sortItems(v) { const key = SORTS[S.f.sort]; return v.slice().sort((a, b) => { const x = key(a), y = key(b); return x < y ? -1 : x > y ? 1 : 0; }); }

function applyFilters(items) {
  const f = S.f;
  let v = items.filter((it) => f.grades.has(it.grade || "-"));
  if (f.dir === "bull") v = v.filter((it) => it.bull && !it.watch);
  if (f.dir === "bear") v = v.filter((it) => !it.bull && !it.watch);
  if (f.liquid) v = v.filter((it) => it.kind !== "share" || it.liquid);
  return sortItems(v);
}

function renderPlan() {
  const el = $("#view-plan");
  const P = S.plan;
  if (!P) return;
  if (!P.plan_date) {
    el.innerHTML = `<div class="hero"><div class="panel">${moodGauge(null)}</div><div class="panel" id="plan-hero-right"></div></div>
      <div class="panel empty"><div class="big">🗓</div><p>No plan yet. It builds by itself after 3:35 PM when the collector is running, or click <b>Build / refresh now</b>.</p>
      <p class="small">The first build downloads data for every NSE stock and takes 15–25 minutes; later builds take a few minutes.</p></div>`;
    renderPlanHero(); return;
  }
  const items = planItems(), f = S.f;
  const showEtfs = items.etfs.length > 0;
  if (f.seg === "etfs" && !showEtfs) f.seg = "top";
  const segBtn = (k, label, n) => `<button data-seg="${k}" class="${f.seg === k ? "on" : ""}">${label}${n !== undefined ? `<span class="count">${fmt0(n)}</span>` : ""}</button>`;
  el.innerHTML = `<div class="hero"><div class="panel">${moodGauge(P.mood)}</div><div class="panel" id="plan-hero-right"></div></div>
    <div class="filters">
      <div class="seg" id="seg">${segBtn("top", "⭐ Top picks")}${segBtn("fno", "Options (F&O)", items.fno.length)}${segBtn("stocks", "Stocks", items.stocks.length)}${showEtfs ? segBtn("etfs", "ETFs", items.etfs.length) : ""}</div>
      <div class="seg" id="dir">${["both", "bull", "bear"].map((k) => `<button data-dir="${k}" class="${f.dir === k ? "on" : ""}">${{ both: "Both", bull: "📈 Bullish", bear: "📉 Bearish" }[k]}</button>`).join("")}</div>
      <span id="grades">${["A", "B", "C", "-"].map((g) => `<span class="chip toggle ${f.grades.has(g) ? "" : "off"}" data-g="${g}" title="${g === "-" ? "Weak: not enough evidence to trade" : esc(GRADE[g]) + " evidence"}">${g === "-" ? "Weak" : g + " " + GRADE[g]}</span>`).join(" ")}
        <span class="chip toggle ${f.liquid ? "" : "off"}" id="liq" title="Hide thinly traded and penny stocks">💧 Liquid only</span></span>
      <input type="search" id="q" placeholder="Search any NSE symbol…" value="${esc(f.q)}" autocomplete="off">
      <select id="sort"><option value="strength">Strongest first</option><option value="score">Most bullish first</option><option value="name">A → Z</option><option value="rsi">Highest RSI</option></select>
      <div class="seg" id="viewmode"><button data-v="cards" class="${f.view === "cards" ? "on" : ""}">▦ Cards</button><button data-v="table" class="${f.view === "table" ? "on" : ""}">☰ Table</button></div>
    </div><div id="plan-list"></div>`;
  $("#sort").value = f.sort;
  renderPlanHero();
  $("#seg").onclick = (e) => { const b = e.target.closest("button"); if (b) { f.seg = b.dataset.seg; S.shown = 24; S.tableShown = 200; renderPlan(); } };
  $("#dir").onclick = (e) => { const b = e.target.closest("button"); if (b) { f.dir = b.dataset.dir; renderPlan(); } };
  $("#grades").onclick = (e) => {
    if (e.target.closest("#liq")) { f.liquid = !f.liquid; return renderPlan(); }
    const c = e.target.closest(".chip"); if (c) { f.grades.has(c.dataset.g) ? f.grades.delete(c.dataset.g) : f.grades.add(c.dataset.g); renderPlan(); }
  };
  $("#q").oninput = (e) => { f.q = e.target.value; renderPlanList(); };
  $("#sort").onchange = (e) => { f.sort = e.target.value; renderPlanList(); };
  $("#viewmode").onclick = (e) => { const b = e.target.closest("button"); if (b) { f.view = b.dataset.v; renderPlan(); } };
  renderPlanList();
}

function searchResults(items, q) {
  // search looks at every segment and grade: someone typing a symbol wants to find it
  const all = [...items.fno, ...items.stocks, ...items.etfs];
  const exact = all.filter((it) => it.sym === q), starts = all.filter((it) => it.sym !== q && it.sym.startsWith(q)), inner = all.filter((it) => !it.sym.startsWith(q) && it.sym.includes(q));
  return [...exact, ...sortItems(starts), ...sortItems(inner)];
}

function skipNote(q) {
  const sk = (S.plan.skips || []).filter((x) => x.symbol === q || x.symbol.startsWith(q)).slice(0, 8);
  if (!sk.length) return "";
  return `<div class="panel" style="margin-bottom:12px"><b>Not rated in this plan</b>${sk.map((x) => `<div class="small" style="margin-top:4px"><b>${esc(x.symbol)}</b>: ${esc(x.reason)}</div>`).join("")}</div>`;
}

function renderPlanList() {
  const el = $("#plan-list"), items = planItems(), f = S.f;
  if (!el) return;
  const q = f.q.trim().toUpperCase();
  if (q) {
    const v = searchResults(items, q);
    const note = skipNote(q);
    if (!v.length) {
      el.innerHTML = note || `<div class="panel empty">No NSE stock, index or option symbol matching “${esc(q)}” is in this plan. Check the spelling (Groww's symbols, e.g. RELIANCE, M&M, BAJAJ-AUTO).</div>`;
      return;
    }
    el.innerHTML = `${note}<div class="muted small" style="margin-bottom:8px">${v.length} match${v.length === 1 ? "" : "es"} for “${esc(q)}” across all segments and grades</div><div class="grid">${v.slice(0, 60).map(cardHTML).join("")}</div>`;
    return;
  }
  if (f.seg === "top") {
    const pick = (arr, n) => { const v = applyFilters(arr).filter((it) => !it.watch); const s = v.filter((it) => it.grade === "A" || it.grade === "B"); return (s.length ? s : v).slice(0, n); };
    const sec = (title, sub, arr) => (arr.length ? `<h3 style="margin:18px 0 4px">${title}</h3><div class="muted small" style="margin-bottom:10px">${sub}</div><div class="grid">${arr.map(cardHTML).join("")}</div>` : "");
    const liquidStocks = items.stocks.filter((it) => it.liquid && !it.raw.t2t && !it.raw.sme);
    const html = sec("🎯 Options (F&O)", "Strongest index and stock option ideas. Click a card for the full plan, chart, OI and reasons.", pick(items.fno, 6)) +
      sec("🏦 Stocks", "Strongest ideas among liquid NSE stocks priced ₹" + esc(S.plan.settings.min_price ?? 20) + " and up, sized to your risk per trade.", pick(liquidStocks, 9)) +
      (items.etfs.length ? sec("🧺 ETFs", "Index, sector, gold and silver funds, listed separately so they don't crowd out stocks.", pick(items.etfs, 3)) : "");
    el.innerHTML = html || `<div class="panel empty">Nothing matches these filters.</div>`;
    return;
  }
  const v = applyFilters(items.all);
  const hidden = items.all.length - v.length;
  const hiddenNote = hidden ? ` · ${fmt0(hidden)} hidden by the filters <button class="btn small" id="show-all">Show all</button>` : "";
  if (!v.length) { el.innerHTML = `<div class="panel empty">Nothing matches these filters.${hidden ? ` <button class="btn small" id="show-all">Show all ${fmt0(hidden)}</button>` : ""}</div>`; bindShowAll(); return; }
  if (f.view === "table") {
    const n = Math.min(S.tableShown, v.length), rows = sortByCol(v);
    el.innerHTML = `<div class="muted small" style="margin-bottom:8px">Showing ${fmt0(n)} of ${fmt0(v.length)} · click a column to sort${hiddenNote}</div>${planTable(rows.slice(0, n))}
      ${v.length > n ? `<div class="more"><button class="btn" id="more">Show ${fmt0(Math.min(500, v.length - n))} more</button></div>` : ""}`;
    bindTable(el);
    const m = $("#more"); if (m) m.onclick = () => { S.tableShown += 500; renderPlanList(); };
    bindShowAll();
    return;
  }
  el.innerHTML = `<div class="muted small" style="margin-bottom:8px">Showing ${fmt0(Math.min(S.shown, v.length))} of ${fmt0(v.length)}${hiddenNote}</div><div class="grid">${v.slice(0, S.shown).map(cardHTML).join("")}</div>
    ${v.length > S.shown ? `<div class="more"><button class="btn" id="more">Show ${fmt0(Math.min(48, v.length - S.shown))} more</button></div>` : ""}`;
  const m = $("#more"); if (m) m.onclick = () => { S.shown += 48; renderPlanList(); };
  bindShowAll();
}
function bindShowAll() {
  const b = $("#show-all");
  if (b) b.onclick = () => { S.f.grades = new Set(["A", "B", "C", "-"]); S.f.dir = "both"; S.f.liquid = false; renderPlan(); };
}

const TABLE_COLS = [
  ["sym", "Symbol"], ["type", "Type"], ["grade", "Grade"], ["score", "Score"], ["dir", "Direction"], ["entry", "Entry"], ["stop", "Stop-loss"],
  ["target", "Target"], ["close", "Close"], ["rsi", "RSI"], ["trend", "Trend"], ["extra", "PCR / Qty"], ["flags", "Flags"]];
function rowVal(it, k) {
  const r = it.raw;
  return { sym: it.sym, type: it.type, grade: it.grade, score: it.score, dir: it.watch ? "Watch" : it.bull ? "Bullish" : "Bearish", entry: it.entry, stop: it.stop,
    target: it.target, close: it.close, rsi: r.rsi, trend: r.trend, extra: it.kind === "fno" ? r.pcr : r.qty,
    flags: [r.low_liquidity ? "Thin" : "", r.penny ? "Penny" : "", r.t2t ? "T2T" : "", r.sme ? "SME" : ""].filter(Boolean).join(" · ") }[k];
}
function sortByCol(v) {
  if (!S.sortCol) return v;
  return v.slice().sort((a, b) => { const x = rowVal(a, S.sortCol), y = rowVal(b, S.sortCol); const c = isNum(x) && isNum(y) ? x - y : String(x ?? "").localeCompare(String(y ?? "")); return S.sortAsc ? c : -c; });
}
function planTable(v) {
  return `<div class="table-wrap"><table><thead><tr>${TABLE_COLS.map(([k, l]) => `<th data-k="${k}" class="${S.sortCol === k ? "sorted" + (S.sortAsc ? " asc" : "") : ""}">${l}</th>`).join("")}</tr></thead>
    <tbody>${v.map((it) => `<tr data-sym="${esc(it.sym)}" data-kind="${it.kind}">${TABLE_COLS.map(([k]) => { const x = rowVal(it, k);
      if (k === "grade") return `<td>${gradeBadge(x)}</td>`;
      if (k === "dir") return `<td class="${x === "Bullish" ? "up" : x === "Bearish" ? "down" : "muted"}">${x}</td>`;
      if (k === "sym") return `<td><b>${esc(x)}</b></td>`;
      if (k === "flags") return `<td class="small ${x ? "amber" : "muted"}">${esc(x || "–")}</td>`;
      return isNum(x) ? `<td class="n">${k === "score" || k === "rsi" ? fmt0(x) : k === "extra" && it.kind !== "fno" ? fmt0(x) : fmt(x)}</td>` : `<td>${esc(x ?? "–")}</td>`; }).join("")}</tr>`).join("")}</tbody></table></div>`;
}
function bindTable(el) {
  $$("th", el).forEach((th) => (th.onclick = () => { S.sortAsc = S.sortCol === th.dataset.k ? !S.sortAsc : false; S.sortCol = th.dataset.k; renderPlanList(); }));
}

// ---------- commodities ----------
function renderCommodities() {
  const el = $("#view-commodities"), P = S.plan;
  if (!P) return;
  const c = (P.commodities || []).map(comItem);
  el.innerHTML = `<div class="panel" style="margin-bottom:14px"><b>MCX commodity futures</b> (crude oil, gold, silver, natural gas, metals). Guidance only:
      Groww's API doesn't support MCX trading, so place these in the Groww app.</div>
    ${c.length ? `<div class="grid">${c.map(cardHTML).join("")}</div>` : `<div class="panel empty"><div class="big">🛢</div>No commodity data in this plan. Groww didn't return MCX data; the 📜 Logs tab says why.</div>`}`;
}

// ---------- track record ----------
// ---------- track record: live alerts on past data + next-day plan setups ----------
const LEVEL_NAME = { ORB: "Opening range (9:15–9:30)", PDH: "Yesterday's high", PDL: "Yesterday's low", RANGE: "Tight 1-hour range", MOVE: "Fast move (% from yesterday's close)" };
let atChart = null, atTimer = null;

async function loadAlertTest() {
  try { S.alertTest = await api("/api/alert-test"); } catch (e) { S.alertTest = { error: e.message }; }
  if (S.tab === "track") renderTrack();
  clearTimeout(atTimer);
  const st = (S.alertTest && S.alertTest.status) || {};
  if (st.running && S.tab === "track") atTimer = setTimeout(loadAlertTest, 3000);   // progress while it runs
}

function groupTable(title, rows, keyName, nameOf) {
  if (!rows || !rows.length) return "";
  return `<div class="panel"><div class="panel-title"><h3>${title}</h3></div><div class="table-wrap"><table><thead><tr><th>${keyName}</th><th>Alerts</th><th>Win rate</th><th>Avg</th><th>Total</th>${rows.some((r) => r.pnl) ? "<th>₹ after costs</th>" : ""}</tr></thead><tbody>
    ${rows.map((r) => `<tr><td><b>${esc(nameOf ? nameOf(r.key) : r.key)}</b></td><td class="n">${fmt0(r.alerts)}</td>
      <td><div class="row"><div class="bar" style="width:80px"><i style="width:${r.win_rate}%;background:${r.win_rate >= 34 ? "var(--green)" : "var(--amber)"}"></i></div>${fmt0(r.win_rate)}%</div></td>
      <td class="n ${r.avg_r >= 0 ? "up" : "down"}">${r.avg_r >= 0 ? "+" : ""}${fmt(r.avg_r)}R</td><td class="n ${r.total_r >= 0 ? "up" : "down"}">${fmt(r.total_r, 1)}R</td>
      ${rows.some((x) => x.pnl) ? `<td class="n ${r.pnl >= 0 ? "up" : "down"}">${rupee(r.pnl)}</td>` : ""}</tr>`).join("")}</tbody></table></div></div>`;
}

function alertTestHTML() {
  const A = S.alertTest;
  if (!A) return `<div class="skeleton"></div>`;
  if (A.error) return `<div class="panel empty">Could not load the alert test: ${esc(A.error)}</div>`;
  const st = A.status || {}, m = A.meta, x = A.summary || {}, set = A.settings || {};
  const runBtn = `<button class="btn primary" id="at-run" ${st.running ? "disabled" : ""}>${st.running ? "Testing…" : m ? "↻ Run again" : "▶ Test the live alerts"}</button>`;
  const head = `<div class="panel-title"><h3>⚡ Live alerts, tested on past data</h3><div class="row">
      <label class="small muted">Days <select id="at-days">${[20, 40, 60, 120, 250].map((d) => `<option ${d === (set.days || 60) ? "selected" : ""}>${d}</option>`).join("")}</select></label>
      <label class="small muted">Stocks <select id="at-stocks">${[0, 10, 20, 50, 100].map((d) => `<option ${d === (set.stocks ?? 20) ? "selected" : ""}>${d}</option>`).join("")}</select></label>${runBtn}</div></div>`;
  const prog = st.running ? `<div class="small">${esc(st.message || "Starting…")}</div><div class="progress"><i style="width:${st.total ? (100 * (st.done || 0)) / st.total : 3}%"></i></div>
      ${A.plan_running ? `<div class="small muted">Paused while the next-day plan builds (it has priority on Groww's rate limit).</div>` : ""}` :
    (st.state === "failed" || st.state === "stopped") ? `<div class="chip r" style="white-space:normal;margin:6px 0">⚠️ ${esc(st.message)}</div>` : "";
  const how = `<div class="small muted" style="margin-top:8px">How it works: every past trading day is replayed through the same rules the collector uses live, one 5-minute candle at a time.
      Each alert “buys” the at-the-money CE or PE of the expiry the collector would pick, at that option's real price when the alert fired (Groww's past option candles, expired contracts included),
      with the live stop-loss and 2× target. The option's later candles decide the result: stop, target, or the ${esc((m && m.exit_by) || "15:10")} exit. If a candle touches both, the stop counts.
      Costs: ${fmt(set.slippage_pct ?? 0.5, 1)}% slippage each way, ₹${fmt0(set.brokerage_per_order ?? 20)} brokerage per order, STT, exchange charges, stamp duty and GST.
      <b>R</b> = multiples of the planned risk; with a 2R target you need a win rate above about 34% (before costs) to come out ahead. Past results don't guarantee future ones.</div>`;
  if (!m) return `<div class="panel" style="margin-bottom:16px">${head}${prog}
      <div class="small" style="margin-top:6px">See how the breakout alerts (opening range, yesterday's high/low, tight 1-hour range) would have done on every index and the most-traded F&O stocks.
      It downloads past 5-minute candles and option prices from Groww: roughly 10–20 minutes for 60 days, in the background. You can keep using the dashboard.</div>${how}</div>`;
  const est = x.basis === "estimate";
  const tiles = `<div class="stats" style="margin:10px 0">
      <div class="stat" title="${fmt0(x.priced)} priced with real option candles, ${fmt0(x.estimated)} estimated"><div class="k">Past alerts</div><div class="v">${fmt0(x.alerts)}</div></div>
      <div class="stat" title="Share of alerts that made money after costs"><div class="k">Win rate</div><div class="v ${x.avg_r >= 0 ? "up" : "down"}">${fmt0(x.win_rate)}%</div></div>
      <div class="stat" title="After slippage and charges, in multiples of the planned risk"><div class="k">Average per alert (R)</div><div class="v ${x.avg_r >= 0 ? "up" : "down"}">${x.avg_r >= 0 ? "+" : ""}${fmt(x.avg_r)}R</div></div>
      ${!est ? `<div class="stat" title="Taking every alert with your current risk per trade (${rupee(x.risk_per_trade)})"><div class="k">Total after costs</div><div class="v ${x.pnl >= 0 ? "up" : "down"}">${rupee(x.pnl)}</div></div>
      <div class="stat"><div class="k">Average ₹ per alert</div><div class="v ${x.avg_pnl >= 0 ? "up" : "down"}">${rupee(x.avg_pnl)}</div></div>
      <div class="stat" title="Largest fall from a high point of the running total"><div class="k">Worst drawdown</div><div class="v down">${rupee(-x.max_drawdown)}</div></div>` :
      `<div class="stat"><div class="k">Worst drawdown</div><div class="v down">−${fmt(x.max_drawdown_r, 1)}R</div></div>`}
      ${x.profit_factor != null ? `<div class="stat" title="Total won ÷ total lost; above 1 makes money"><div class="k">Profit factor</div><div class="v ${x.profit_factor >= 1 ? "up" : "down"}">${fmt(x.profit_factor)}</div></div>` : ""}</div>`;
  const verdict = x.alerts ? `<div class="panel ${x.avg_r > 0 ? "" : "warn"}" style="margin-bottom:12px">${x.avg_r > 0 ?
      `✅ Over these ${fmt0(m.days)} days, taking every alert would have made money after costs (${x.avg_r >= 0 ? "+" : ""}${fmt(x.avg_r)}R per alert). The tables below show which levels and times did best.` :
      `⚠️ Over these ${fmt0(m.days)} days, taking every alert would have <b>lost</b> money after costs (${fmt(x.avg_r)}R per alert). Look at the tables below: some levels, times or symbols may do better than others. Be selective, and keep to the stop-loss.`}
      ${est ? `<div class="small muted" style="margin-top:6px">Groww returned no past option prices, so these are estimates from the index/stock move (delta 0.5, no time decay, before costs). Rupee results need option prices.</div>` :
        x.estimated ? `<div class="small muted" style="margin-top:6px">${fmt0(x.estimated)} alert${x.estimated === 1 ? "" : "s"} had no past option prices and ${x.estimated === 1 ? "is" : "are"} left out of these numbers.</div>` : ""}</div>` :
    `<div class="panel empty">No alerts fired in this period.</div>`;
  const trades = (A.trades || []), shown = S.atShown || 100;
  const rows = trades.slice(0, shown).map((t) => `<tr data-sym="${esc(t.underlying)}"><td>${esc(t.date)}</td><td>${timeIST(t.time)}</td><td><b>${esc(t.underlying)}</b></td><td>${esc(LEVEL_NAME[t.level] || t.level)}</td>
      <td class="${String(t.action).includes("CE") ? "up" : "down"}">${esc(t.action)}</td><td class="small">${esc(t.option || "–")}</td>
      <td class="n">${t.entry != null ? fmt(t.entry) : "–"}</td><td class="n">${t.stop_loss != null ? fmt(t.stop_loss) : "–"}</td><td class="n">${t.target != null ? fmt(t.target) : "–"}</td><td class="n">${t.exit != null ? fmt(t.exit) : "–"}</td>
      <td class="small ${t.result === "target" ? "up" : String(t.result).startsWith("stop") ? "down" : "muted"}">${esc(t.result)}${t.priced_with === "estimate" ? " · est." : ""}</td>
      <td class="n ${t.r_net >= 0 ? "up" : "down"}">${t.r_net != null ? (t.r_net >= 0 ? "+" : "") + fmt(t.r_net) + "R" : "–"}</td><td class="n ${t.pnl >= 0 ? "up" : "down"}">${t.pnl != null ? rupee(t.pnl) : "–"}</td></tr>`).join("");
  return `<div class="panel" style="margin-bottom:16px">${head}${prog}
      <div class="small muted">Tested ${esc(m.from)} to ${esc(m.to)} (${fmt0(m.days)} trading days) on ${fmt0((m.symbols || []).length)} symbols · ran ${esc(String(m.ran_at).slice(0, 16).replace("T", " "))} IST.
        Rupee figures use your current risk per trade (${rupee(x.risk_per_trade)}) and today's lot sizes.</div>
      ${tiles}${verdict}
      ${(x.equity || []).length > 1 ? `<div class="panel" style="margin-bottom:12px"><div class="panel-title"><h3>Running total, taking every alert</h3><span class="muted small">${est ? "in R (estimate)" : "₹ after costs"}</span></div><div id="at-chart" style="height:240px"></div></div>` : ""}
      <div class="grid2">${groupTable("By level", x.by_level, "Level", (k) => LEVEL_NAME[k] || k)}${groupTable("Calls vs puts", x.by_side, "Alert")}
        ${groupTable("By time of day", x.by_hour, "Hour (IST)")}${groupTable("How trades ended", x.by_result, "Exit")}</div>
      ${groupTable("By symbol", x.by_symbol, "Symbol")}
      ${trades.length ? `<div class="panel" style="margin-top:12px"><div class="panel-title"><h3>Every past alert</h3><span class="muted small">newest first · ${fmt0(Math.min(shown, trades.length))} of ${fmt0(A.trades_total ?? trades.length)}${(A.trades_total ?? 0) > trades.length ? ` (latest ${fmt0(trades.length)} loaded)` : ""}</span></div>
        <div class="table-wrap" style="max-height:560px"><table class="free"><thead><tr><th>Date</th><th>Time</th><th>Symbol</th><th>Level</th><th>Alert</th><th>Option</th><th>Entry</th><th>Stop</th><th>Target</th><th>Exit</th><th>Result</th><th>R</th><th>₹</th></tr></thead>
        <tbody>${rows}</tbody></table></div>${trades.length > shown ? `<div class="more"><button class="btn" id="at-more">Show ${fmt0(Math.min(200, trades.length - shown))} more</button></div>` : ""}</div>` : ""}
      ${how}</div>`;
}

function drawAlertEquity() {
  const el = $("#at-chart"), x = S.alertTest && S.alertTest.summary;
  if (atChart) { try { atChart.remove(); } catch (e) { /* already gone */ } atChart = null; }
  if (!el || !x || !(x.equity || []).length) return;
  atChart = LightweightCharts.createChart(el, {
    autoSize: true, handleScroll: { vertTouchDrag: false }, layout: { background: { color: "#0d1426" }, textColor: "#8b96b3", fontSize: 11 },
    grid: { vertLines: { color: "#161f36" }, horzLines: { color: "#161f36" } }, rightPriceScale: { borderColor: "#22304f" },
    timeScale: { borderColor: "#22304f", timeVisible: true, secondsVisible: false }, crosshair: { mode: 0 },
    localization: { priceFormatter: (p) => (x.basis === "estimate" ? fmt(p) + "R" : rupee(p)) },
  });
  let last = 0;
  const pts = x.equity.map((e) => { let t = Math.floor(new Date(e.time).getTime() / 1000) + 19800; if (t <= last) t = last + 1; last = t; return { time: t, value: e.value }; });
  const up = pts[pts.length - 1].value >= 0;
  const ser = atChart.addAreaSeries({ lineColor: up ? "#22c55e" : "#f05252", topColor: up ? "rgba(34,197,94,.25)" : "rgba(240,82,82,.25)", bottomColor: "rgba(0,0,0,0)", lineWidth: 2, priceLineVisible: false });
  ser.setData(pts);
  ser.createPriceLine({ price: 0, color: "#4a5578", lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  atChart.timeScale().fitContent();
}

// "Holding VWAP" / "Lost VWAP" for an early mover (the one direction pattern that held up on past days)
function vwapChip(e, small) {
  if (!e || !e.vwap_side) return "";
  const up = e.dir === "UP", lost = e.vwap_side === "lost";
  const tip = lost ? `Back ${up ? "below" : "above"} VWAP (the day's average traded price) after moving ${up ? "up" : "down"}. On past days, movers like this kept going less often than ones holding VWAP. A reason not to chase it.`
    : `Still ${up ? "above" : "below"} VWAP (the day's average traded price), on the side of its move.`;
  return `<span class="chip ${lost ? "a" : ""}" style="${small ? "padding:1px 6px;font-size:10px" : ""}" title="${esc(tip)}">${lost ? "↩ Lost VWAP" : "Holding VWAP"}</span>`;
}

// ---------- track record: early mover score on past days ----------
let etTimer = null;
async function loadEarlyTest() {
  try { S.earlyTest = await api("/api/early-test"); } catch (e) { S.earlyTest = { error: e.message }; }
  if (S.tab === "track") renderTrack();
  clearTimeout(etTimer);
  const st = (S.earlyTest && S.earlyTest.status) || {};
  if (st.running && S.tab === "track") etTimer = setTimeout(loadEarlyTest, 3000);
}

function earlyTestHTML() {
  const A = S.earlyTest;
  if (!A) return `<div class="skeleton"></div>`;
  if (A.error) return `<div class="panel empty">Could not load the early mover test: ${esc(A.error)}</div>`;
  const st = A.status || {}, m = A.meta, x = (m && m.summary) || {}, rule = A.rule || {};
  const runBtn = `<button class="btn primary" id="et-run" ${st.running ? "disabled" : ""}>${st.running ? "Testing…" : m ? "↻ Run again" : "▶ Test the early mover score"}</button>`
    + (A.has_download && m && !st.running ? ` <button class="btn" id="et-rescore" title="Score the candles already downloaded again with the current version of the score: a minute or two, no Groww calls">⟳ Re-score last download</button>` : "");
  const head = `<div class="panel-title"><h3>🚀 Early mover score, tested on past days</h3><div class="row">
      <label class="small muted">Days <select id="et-days">${[30, 60, 90, 120].map((d) => `<option ${d === ([30, 60, 90, 120].includes(m && m.days) ? m.days : 60) ? "selected" : ""}>${d}</option>`).join("")}</select></label>${runBtn}</div></div>`;
  const prog = st.running ? `<div class="small">${esc(st.message || "Starting…")}</div><div class="progress"><i style="width:${st.total ? (100 * (st.done || 0)) / st.total : 3}%"></i></div>
      ${A.plan_running ? `<div class="small muted">Paused while the next-day plan builds.</div>` : ""}` :
    (st.state === "failed" || st.state === "stopped") ? `<div class="chip r" style="white-space:normal;margin:6px 0">⚠️ ${esc(st.message)}</div>` : "";
  const how = `<div class="small muted" style="margin-top:8px">How it works: for every past trading day and every F&amp;O stock, the score is worked out at ${esc(((m && m.checkpoints) || ["09:30", "09:45", "10:00", "10:30", "11:00"]).join(", "))}
      from only what was known at that moment (the day's 5-minute candles and volume, the stock's usual volume pace over its previous 10 sessions, NIFTY, futures open interest,
      sector peers and the daily chart), with exactly the code the live view uses. Then it checks what happened next. 🚀 flag = score ${fmt0(rule.score ?? 70)}+ while ${fmt0(rule.min_move ?? 1)}–${fmt0(rule.max_move ?? 6)}% from yesterday's close.
      <b>Kept going</b> = the price at 3:10 PM was further in the flagged direction than at the flag (for a fall: lower). Moves are on the share price, before costs unless marked (about 0.1% for an intraday round trip).
      News and option IV are not in the score: Groww has no news feed and no past IV. Past results don't guarantee future ones.</div>`;
  if (!m) return `<div class="panel" style="margin-bottom:16px">${head}${prog}
      <div class="small" style="margin-top:6px">See how often the early mover score picked stocks that kept going, how many of the days' big movers (5%+) it flagged, and how early.
      It downloads past 5-minute candles and futures data for every F&amp;O stock from Groww: roughly 10–30 minutes for 60 days, in the background.</div>${how}</div>`;
  const f = x.flagged || {}, mv = x.moving || {}, bm = x.big_movers || {}, main = x.main || "09:45";
  const better = f.n && mv.n && f.kept_going >= mv.kept_going + 3 && f.avg_ret > mv.avg_ret;
  const tiles = `<div class="stats" style="margin:10px 0">
      <div class="stat" title="Stocks flagged at ${main} on an average day"><div class="k">Flagged per day (${main})</div><div class="v">${fmt(f.per_day ?? 0, 1)}</div></div>
      <div class="stat" title="Flagged stocks that were further in the flagged direction at 3:10 PM than at the flag"><div class="k">Kept going</div><div class="v ${f.kept_going >= 50 ? "up" : "down"}">${f.n ? fmt0(f.kept_going) + "%" : "–"}</div></div>
      <div class="stat" title="Average move from the flag to 3:10 PM, in the flagged direction"><div class="k">Avg move after flag</div><div class="v ${f.avg_ret >= 0 ? "up" : "down"}">${f.n ? pct(f.avg_ret, 2) : "–"}</div></div>
      <div class="stat" title="Average best move after the flag (before 3:30 PM)"><div class="k">Avg best run</div><div class="v up">${f.n ? pct(f.avg_best, 2) : "–"}</div></div>
      <div class="stat" title="Flagged stocks that ended the day 5% or more in the flagged direction"><div class="k">Ended 5%+ that way</div><div class="v">${f.n ? fmt0(f.ended_big) + "%" : "–"}</div></div>
      <div class="stat" title="Stock-days that ended 5%+ up or down, and how many were flagged the right way by 11:00"><div class="k">Big movers flagged</div><div class="v">${fmt0(bm.caught ?? 0)} of ${fmt0(bm.n ?? 0)}</div></div></div>`;
  const inPlay = f.n && mv.n && f.ended_big >= 2 * Math.max(1, mv.ended_big);
  const direction = f.n && f.kept_going >= 55 && f.avg_ret > 0.1;
  const vs = (x.vwap_side || []).find((v) => v.when === "10:00 to 11:00");
  const t3 = x.top3 || {}, t3m = x.top3_move || {};
  const verdict = !f.n ? `<div class="panel empty">No stock was flagged at ${main} in this period.</div>` :
    `<div class="panel ${inPlay && direction ? "" : "warn"}" style="margin-bottom:12px">
      <div>${inPlay ? "✅" : "⚠️"} <b>Finding stocks in play:</b> ${fmt0(f.ended_big)}% of the stocks flagged at ${main} ended the day 5%+ in that direction, against ${fmt0(mv.ended_big)}% of every stock moving 1–6% then${inPlay ? "" : " (not a clear difference)"}.
        ${t3.n && t3m.n ? `The 3 highest scores each morning ended 5%+ ${fmt0(t3.ended_big)}% of the time; the 3 biggest moves so far, ${fmt0(t3m.ended_big)}%${t3.ended_big <= t3m.ended_big + 2 ? ", so the score did about as well as simply sorting by % change" : ""}.` : ""}</div>
      <div style="margin-top:6px">${direction ? "✅" : "⚠️"} <b>Which way next:</b> flagged stocks kept going in the same direction until 3:10 PM <b>${fmt0(f.kept_going)}%</b> of the time (average ${pct(f.avg_ret, 2)} before costs), against ${fmt0(mv.kept_going)}% (${pct(mv.avg_ret, 2)}) for any mover.
        ${direction ? "" : "That is a coin flip: <b>the score is not a buy or sell signal</b>."}${vs && vs.lost.n && vs.holding.n ? ` One pattern: after 10:00, stocks on the list that had lost VWAP kept going ${fmt0(vs.lost.kept_going)}% of the time (${pct(vs.lost.avg_ret, 2)}), those holding it ${fmt0(vs.holding.kept_going)}% (${pct(vs.holding.avg_ret, 2)}).` : ""}</div>
      ${bm.n ? `<div class="small" style="margin-top:6px">Of the ${fmt0(bm.n)} times a stock ended the day 5%+ up or down, ${fmt0(bm.caught)} (${fmt0(bm.caught_pct)}%) were flagged the right way by 11:00${bm.by_checkpoint && bm.by_checkpoint["09:30"] != null ? ` (${fmt0(bm.by_checkpoint["09:20"] ?? 0)} by 9:20, ${fmt0(bm.by_checkpoint["09:30"])} by 9:30, ${fmt0(bm.by_checkpoint["09:45"] ?? 0)} by 9:45)` : ""}${bm.avg_move_when_flagged != null ? `, on average when they were ${fmt(bm.avg_move_when_flagged, 1)}% along (they ended ${fmt(bm.avg_day_move, 1)}% away)` : ""}.</div>` : ""}</div>`;
  const statRow = (k, r, extra = "") => `<tr><td><b>${esc(k)}</b>${extra}</td><td class="n">${fmt0(r.n || 0)}</td><td class="n ${r.kept_going >= 50 ? "up" : "down"}">${r.n ? fmt0(r.kept_going) + "%" : "–"}</td>
      <td class="n ${r.avg_ret >= 0 ? "up" : "down"}">${r.n ? pct(r.avg_ret, 2) : "–"}</td><td class="n up">${r.n ? pct(r.avg_best, 2) : "–"}</td><td class="n down">${r.n ? pct(r.avg_worst, 2) : "–"}</td><td class="n">${r.n ? fmt0(r.ended_big) + "%" : "–"}</td></tr>`;
  const thead = (k) => `<thead><tr><th>${k}</th><th>Cases</th><th>Kept going</th><th>Avg move to 3:10</th><th>Avg best</th><th>Avg worst</th><th>Ended 5%+</th></tr></thead>`;
  const bands = (x.bands || []).length ? `<div class="panel"><div class="panel-title"><h3>By score, stocks moving 1–6% at ${main}</h3></div><div class="table-wrap"><table>${thead("Score")}<tbody>
      ${x.bands.map((b) => statRow(b.band, b)).join("")}</tbody></table></div><div class="small muted" style="margin-top:6px">If the score finds stocks in play, <b>Ended 5%+</b> rises from top to bottom. If it also told the direction, <b>Kept going</b> would rise too.</div></div>` : "";
  const cps = (x.by_checkpoint || []).length ? `<div class="panel"><div class="panel-title"><h3>By time of the check</h3></div><div class="table-wrap"><table>${thead("Flagged at")}<tbody>
      ${x.by_checkpoint.map((c) => statRow(c.checkpoint, c.flagged || {}, ` <span class="muted small">(any mover: ${c.moving && c.moving.n ? fmt0(c.moving.kept_going) + "%" : "–"})</span>`)).join("")}</tbody></table></div></div>` : "";
  const sides = `<div class="panel"><div class="panel-title"><h3>Flagged at ${main}</h3></div><div class="table-wrap"><table>${thead("Group")}<tbody>
      ${statRow("🚀 Flagged", f)}${statRow("▲ Flagged up", x.flagged_up || {})}${statRow("▼ Flagged down", x.flagged_down || {})}${statRow("Top 3 scores each morning", x.top3 || {})}${x.top3_move ? statRow("Top 3 % moves each morning", x.top3_move) : ""}
      ${statRow("Any stock moving 1–6%", mv)}${statRow("Every stock", x.all || {})}${(x.halves || []).map((h) => statRow(`Flagged, ${h.from} to ${h.to}`, h)).join("")}</tbody></table></div></div>`;
  const PART = { volume: "Volume pace", vs_nifty: "vs NIFTY", vwap: "VWAP", breakout: "Breakout", gap: "Gap", oi: "Futures OI", sector: "Sector peers", squeeze: "Squeeze before" };
  const parts = (x.parts || []).length ? `<div class="panel"><div class="panel-title"><h3>Which signs mattered</h3><span class="muted small">stocks moving 1–6% at ${main}, split at each sign's median</span></div><div class="table-wrap"><table>
      <thead><tr><th>Sign</th><th>Points</th><th>Kept going: strong sign</th><th>weak sign</th><th>Avg move: strong</th><th>weak</th></tr></thead><tbody>
      ${x.parts.map((p) => `<tr><td><b>${esc(PART[p.part] || p.part)}</b></td><td class="n">${fmt0(p.weight)}</td><td class="n">${isNum(p.kept_going_high) ? fmt0(p.kept_going_high) + "%" : "–"}</td><td class="n">${isNum(p.kept_going_low) ? fmt0(p.kept_going_low) + "%" : "–"}</td>
        <td class="n ${p.avg_ret_high >= 0 ? "up" : "down"}">${pct(p.avg_ret_high, 2)}</td><td class="n ${p.avg_ret_low >= 0 ? "up" : "down"}">${pct(p.avg_ret_low, 2)}</td></tr>`).join("")}</tbody></table></div></div>` : "";
  const vwapT = (x.vwap_side || []).length ? `<div class="panel"><div class="panel-title"><h3>Holding VWAP vs lost VWAP</h3><span class="muted small">stocks on the Early movers list (score ${fmt0(S.live && S.live.early && S.live.early.show_score || 40)}+, moving 1–6%)</span></div><div class="table-wrap"><table>${thead("Checked at")}<tbody>
      ${x.vwap_side.map((v) => statRow(`${v.when}: holding VWAP`, v.holding) + statRow(`${v.when}: ↩ lost VWAP`, v.lost)).join("")}</tbody></table></div>
      <div class="small muted" style="margin-top:6px">Holding = still on the side of VWAP (the day's average traded price) that matches the move. Lost = back through it.</div></div>` : "";
  const big = (bm.list || []).slice(0, 60);
  const bigT = big.length ? `<div class="panel"><div class="panel-title"><h3>The days' big movers (5%+)</h3><span class="muted small">newest first · ${fmt0(Math.min(60, (bm.list || []).length))} of ${fmt0((bm.list || []).length)}</span></div>
      <div class="table-wrap" style="max-height:420px"><table class="free"><thead><tr><th>Date</th><th>Symbol</th><th>Day</th><th>Flagged at</th><th>Move then</th></tr></thead><tbody>
      ${big.map((b) => `<tr data-sym="${esc(b.symbol)}"><td>${esc(b.date)}</td><td><b>${esc(b.symbol)}</b></td><td class="n ${b.day_chg >= 0 ? "up" : "down"}">${pct(b.day_chg, 1)}</td>
        <td>${b.flagged_at ? "🚀 " + esc(b.flagged_at) : `<span class="muted">not flagged</span>`}</td><td class="n">${isNum(b.chg_then) ? pct(b.chg_then, 1) : "–"}</td></tr>`).join("")}</tbody></table></div></div>` : "";
  const fl = (A.flags || []).slice(0, S.etShown || 100);
  const flT = fl.length ? `<div class="panel" style="margin-top:12px"><div class="panel-title"><h3>Every past flag</h3><span class="muted small">first flag of each stock and day · newest first · ${fmt0(fl.length)} of ${fmt0((A.flags || []).length)}</span></div>
      <div class="table-wrap" style="max-height:520px"><table class="free"><thead><tr><th>Date</th><th>At</th><th>Symbol</th><th>Score</th><th>Move then</th><th>Then to 3:10</th><th>Best</th><th>Day</th><th>Why</th></tr></thead><tbody>
      ${fl.map((r) => `<tr data-sym="${esc(r.symbol)}"><td>${esc(r.date)}</td><td>${esc(r.checkpoint)}</td><td><b>${esc(r.symbol)}</b></td><td class="n ${r.dir === "UP" ? "up" : "down"}">${r.dir === "UP" ? "▲" : "▼"} ${fmt0(r.score)}</td>
        <td class="n">${pct(r.chg, 1)}</td><td class="n ${r.ret_exit >= 0 ? "up" : "down"}">${pct(r.ret_exit, 2)}</td><td class="n up">${pct(r.mfe, 2)}</td><td class="n ${r.day_chg >= 0 ? "up" : "down"}">${pct(r.day_chg, 1)}</td>
        <td class="small muted" style="white-space:normal;min-width:240px">${esc(r.why)}</td></tr>`).join("")}</tbody></table></div>
      ${(A.flags || []).length > fl.length ? `<div class="more"><button class="btn" id="et-more">Show more</button></div>` : ""}</div>` : "";
  return `<div class="panel" style="margin-bottom:16px">${head}${prog}
      <div class="small muted">Tested ${esc(m.from)} to ${esc(m.to)} (${fmt0(m.days)} trading days) on ${fmt0(m.stocks)} F&amp;O stocks${m.with_oi != null ? ` (${fmt0(m.with_oi)} with futures OI)` : ""} · ran ${esc(String(m.ran_at).slice(0, 16).replace("T", " "))} IST.</div>
      ${tiles}${verdict}<div class="grid2">${sides}${bands}</div><div class="grid2" style="margin-top:12px">${cps}${parts}</div>${vwapT ? `<div style="margin-top:12px">${vwapT}</div>` : ""}
      <div style="margin-top:12px">${bigT}</div>${flT}${how}</div>`;
}

function renderTrack() {
  const el = $("#view-track"), P = S.plan;
  if (!el) return;
  const t = (P && P.track) || [], th = trackHeadline(t);
  const rows = t.map((r) => `<tr><td><b>${esc(r.setup)}</b></td><td class="${r.side === "LONG" ? "up" : "down"}">${esc(r.side)}</td><td>${gradeBadge(r.grade)}</td>
      <td class="n">${fmt0(r.signals)}</td><td class="n">${fmt0(r.triggered)}</td><td><div class="row"><div class="bar" style="width:110px"><i style="width:${r["win_rate_%"]}%;background:${r["win_rate_%"] >= 40 ? "var(--green)" : "var(--amber)"}"></i></div>${fmt0(r["win_rate_%"])}%</div></td>
      <td class="n ${r.avg_R >= 0 ? "up" : "down"}">${r.avg_R >= 0 ? "+" : ""}${fmt(r.avg_R)}R</td><td class="n ${r.total_R >= 0 ? "up" : "down"}">${fmt(r.total_R, 1)}R</td></tr>`).join("");
  const plan = !t.length ? `<div class="panel empty"><div class="big">🧪</div>No track record for the next-day plan yet. It's measured when the plan is built.</div>` :
    `<div class="stats" style="margin-bottom:14px">
      <div class="stat"><div class="k">Setups that triggered</div><div class="v">${th ? th.n : 0}</div></div>
      <div class="stat"><div class="k">Win rate</div><div class="v">${th ? fmt0(th.win) + "%" : "–"}</div></div>
      <div class="stat"><div class="k">Average per trade</div><div class="v ${th && th.r >= 0 ? "up" : "down"}">${th ? (th.r >= 0 ? "+" : "") + fmt(th.r) + "R" : "–"}</div></div>
      <div class="stat"><div class="k">Window</div><div class="v">${P.backtest_days} days</div></div></div>
    <div class="panel small" style="margin-bottom:14px">How the same setups did on past data: for each past day with a setup, the next day is simulated (entry only if the level breaks;
      stop assumed hit first if both are touched; otherwise exit at the close; ~0.1% costs). <b>R</b> = multiples of the planned risk. With a 2R target, a win rate above ~34% is profitable.
      This is the share/index move, not option P&L. Past results don't guarantee future ones.</div>
    <div class="table-wrap"><table><thead><tr><th>Setup</th><th>Side</th><th>Grade</th><th>Signals</th><th>Triggered</th><th>Win rate</th><th>Avg</th><th>Total</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  const keep = el.querySelector(".table-wrap[style*='560px']"), scroll = keep ? keep.scrollTop : 0;
  el.innerHTML = earlyTestHTML() + alertTestHTML() + `<h3 style="margin:22px 0 10px">🗓 Next-day plan setups, tested on past data</h3>` + plan;
  const kept = el.querySelector(".table-wrap[style*='560px']"); if (kept) kept.scrollTop = scroll;
  drawAlertEquity();
  const b = $("#at-run");
  if (b) b.onclick = async () => {
    b.disabled = true;
    try {
      const r = await api("/api/alert-test/run", { method: "POST", body: JSON.stringify({ days: +$("#at-days").value, stocks: +$("#at-stocks").value }) });
      toast(r.started ? "Testing the live alerts on past data. This runs in the background; the results appear here." : r.message);
    } catch (e) { toast("Could not start the test: " + esc(e.message), "err"); }
    loadAlertTest();
  };
  const more = $("#at-more"); if (more) more.onclick = () => { S.atShown = (S.atShown || 100) + 200; renderTrack(); };
  const startEarly = async (btn, reuse) => {
    btn.disabled = true;
    try {
      const r = await api("/api/early-test/run", { method: "POST", body: JSON.stringify({ days: +$("#et-days").value, reuse }) });
      toast(r.started ? (reuse ? "Re-scoring the downloaded days. This takes a minute or two; the results appear here."
        : "Testing the early mover score on past days. This runs in the background; the results appear here.") : r.message);
    } catch (e) { toast("Could not start the test: " + esc(e.message), "err"); }
    loadEarlyTest();
  };
  const eb = $("#et-run"); if (eb) eb.onclick = () => startEarly(eb, false);
  const er = $("#et-rescore"); if (er) er.onclick = () => startEarly(er, true);
  const em = $("#et-more"); if (em) em.onclick = () => { S.etShown = (S.etShown || 100) + 200; renderTrack(); };
}

// ---------- live ----------
async function loadLive(force) {
  let L;
  try { L = await api("/api/live"); } catch (e) { if (!S.live) $("#view-live").innerHTML = `<div class="panel empty">Could not load live data: ${esc(e.message)}</div>`; return; }
  const c = (S.status && S.status.collector) || {};
  const key = JSON.stringify([L.signals, L.scanner, L.market_open, L.session, L.is_today, L.prices_basis, c.running, c.symbols_live, c.symbols, c.feed_ok, c.chain_ok, c.updated ? 1 : 0, Math.floor(Date.now() / 60000)]);
  S.live = L;
  if (!force && key === S.liveKey && $("#px-body")) return renderPrices();   // only prices changed: update just that panel
  S.liveKey = key;
  renderLive();
}

// ---------- live prices panel (every watched symbol, refreshed every 2 s) ----------
function renderPrices() {
  const L = S.live, body = $("#px-body");
  if (!L || !body) return;
  const mode = S.pxMode || "moves", q = (S.pxQ || "").trim().toUpperCase();
  const E = L.early || {}, showAt = E.show_score ?? 40;
  let rows = (L.prices || []).filter((p) => isNum(p.change_pct));
  if (q) rows = rows.filter((p) => p.symbol.includes(q));
  const sc = (p) => (p.early && isNum(p.early.score) ? p.early.score : -1);
  rows = mode === "up" ? rows.filter((p) => p.change_pct > 0).sort((a, b) => b.change_pct - a.change_pct)
    : mode === "down" ? rows.filter((p) => p.change_pct < 0).sort((a, b) => a.change_pct - b.change_pct)
    : mode === "all" ? rows.sort((a, b) => b.change_pct - a.change_pct)
    : mode === "early" ? rows.filter((p) => sc(p) >= showAt).sort((a, b) => sc(b) - sc(a) || Math.abs(b.change_pct) - Math.abs(a.change_pct))
    : rows.sort((a, b) => Math.abs(b.change_pct) - Math.abs(a.change_pct));
  const total = rows.length, cap = mode === "all" || mode === "early" || q ? 400 : 15;
  rows = rows.slice(0, cap);
  const big = (p) => Math.abs(p.change_pct) >= (p.is_index ? 1 : 3);
  const maxAbs = Math.max(1, ...rows.map((p) => Math.abs(p.change_pct)));
  const last = $("#px-last"); if (last) last.textContent = mode === "early" ? "Early mover score · why" : "Day low – high";
  const lastCell = (p) => {
    const e = p.early;
    if (mode !== "early") return `<td class="n muted small">${isNum(p.low) && isNum(p.high) ? `${fmt(p.low)} – ${fmt(p.high)}` : "–"}</td>`;
    const up = e.dir === "UP";
    return `<td style="text-align:left;min-width:230px;white-space:normal"><div class="row" style="gap:8px;flex-wrap:nowrap"><b class="${e.flag ? (up ? "up" : "down") : ""}">${e.flag ? "🚀 " : ""}${e.score}</b>
        <div class="bar" style="width:70px"><i style="width:${e.score}%;background:${up ? "var(--green)" : "var(--red)"}"></i></div>
        <span class="muted small">${up ? "▲ up" : "▼ down"}${e.flagged_at ? ` · flagged ${timeIST(e.flagged_at)}` : ""}</span>${vwapChip(e, true)}</div>
      <div class="small muted" style="margin-top:2px">${esc((e.why || []).slice(0, 4).join(" · "))}</div></td>`;
  };
  const badge = (p) => {
    const e = p.early;
    if (mode === "early" || !e || !isNum(e.score) || e.score < showAt) return "";
    const up = e.dir === "UP";
    return ` <span class="chip ${e.flag ? (up ? "g" : "r") : ""}" style="padding:1px 6px;font-size:10px" title="Early mover score ${e.score}/100 (${up ? "up" : "down"}${e.vwap_side === "lost" ? ", lost VWAP" : ""}): ${esc((e.why || []).join("; "))}">${e.flag ? "🚀 " : ""}${e.score}${e.vwap_side === "lost" ? " ↩" : ""}</span>`;
  };
  const empty = q ? `No watched symbol matches “${esc(q)}”. Live prices cover the indices and NSE F&amp;O stocks.`
    : mode === "early" ? (E.updated ? `No stock scores ${showAt} or more right now. Scores are worked out every 5 minutes for F&amp;O stocks at least 0.6% away from yesterday's close (${esc(E.status || "")}).`
      : !L.market_open ? "Early mover scores appear during market hours, from 9:20 AM."
      : L.early == null ? "The collector isn't sending early mover scores. If you updated the app while it was running, restart it: press Ctrl+C in the Terminal, then run ./start.sh."
      : E.status && E.status !== "starting" ? `Working on it: ${esc(E.status)}. Scores show up here as they come in, and are refreshed every 5 minutes.`
      : "Early mover scores appear from 9:20 AM, once the first 5-minute candles close, and are refreshed every 5 minutes.")
    : "Prices appear here once the market opens and the collector is running.";
  body.innerHTML = rows.length ? rows.map((p) => `<tr data-sym="${esc(p.symbol)}" class="${p.age_s > 60 ? "muted" : ""}">
      <td><b>${esc(p.symbol)}</b>${p.is_index ? ` <span class="chip" style="padding:1px 6px;font-size:10px">Index</span>` : ""}${big(p) ? ` <span title="Big move today">⚡</span>` : ""}${badge(p)}</td>
      <td class="n num">${fmt(p.ltp)}</td>
      <td class="n"><div class="row" style="justify-content:flex-end;gap:8px"><div class="bar" style="width:60px"><i style="width:${Math.min(100, (Math.abs(p.change_pct) / maxAbs) * 100)}%;background:${p.change_pct >= 0 ? "var(--green)" : "var(--red)"}"></i></div><b class="${p.change_pct >= 0 ? "up" : "down"}">${pct(p.change_pct, 2)}</b></div></td>
      ${lastCell(p)}</tr>`).join("")
    : `<tr><td colspan="4" class="muted" style="white-space:normal">${empty}</td></tr>`;
  const note = $("#px-note");
  if (note) {
    const basis = L.prices_basis === "prev_close" ? "Change from yesterday's close" : "Change since the first price recorded today";
    const upd = L.prices_updated ? ` · updated ${timeIST(L.prices_updated)} IST` : "";
    note.textContent = mode === "early"
      ? `Early mover score 0–100: how much a stock is in play today, not which way it goes next · worked out every 5 minutes${E.updated ? ` (last ${timeIST(E.updated)} IST)` : ""} · 🚀 = score ${E.flag_score ?? 70}+ while ${fmt((E.flag_move || [1, 6])[0], 0)}–${fmt((E.flag_move || [1, 6])[1], 0)}% from yesterday's close · ${fmt0(rows.length)} stock${rows.length === 1 ? "" : "s"} scoring ${showAt}+`
      : `${basis}${upd} · showing ${fmt0(rows.length)} of ${fmt0(total)}${L.market_open ? " · refreshes every 2 s" : ""}`;
  }
}

function earlyHowHTML(E) {
  const M = S.earlyTest && S.earlyTest.meta, T = M && M.summary, f = T && T.flagged, mv = T && T.moving;
  const vs = ((T && T.vwap_side) || []).find((x) => x.when === "10:00 to 11:00");
  const past = f && f.n ? `<div style="margin-top:6px">On past days (${esc(M.from)} to ${esc(M.to)}): <b>${fmt0(f.ended_big)}%</b> of the stocks flagged 🚀 at 9:45 ended the day 5%+ that way,
      against ${fmt0(mv.ended_big)}% of any stock moving 1–6%. So it does find stocks in play. But they kept going in the same direction until 3:10 PM only <b>${fmt0(f.kept_going)}%</b> of the time
      (${pct(f.avg_ret, 2)} on average, before costs): <b>it does not tell you which way a stock goes next.</b>${vs && vs.lost.n && vs.holding.n ? ` After 10:00, movers that had lost VWAP kept going ${fmt0(vs.lost.kept_going)}% of the time, against ${fmt0(vs.holding.kept_going)}% for those holding it.` : ""}
      <a href="#" data-goto="track">Details in Track record</a>.</div>`
    : `<div style="margin-top:6px">See how often it was right on past days in <a href="#" data-goto="track">Track record</a>.</div>`;
  return `<div class="small muted" style="margin-top:10px">What it is for: a short list of the stocks that are <b>in play</b> today, early. It is not a buy or sell signal.
    The score adds up the signs big intraday moves usually come with: volume running ahead of its usual pace for the time of day (25 points), beating or trailing NIFTY (15), holding above or below VWAP (15),
    breaking the opening range, yesterday's high/low or a 20-day high/low (15), a gap that is holding (10), futures open interest rising with the price (10),
    sector peers moving the same way (5), and a tight squeeze before today (5). <b>↩ Lost VWAP</b> (from 9:40) = the stock is back on the wrong side of the day's average traded price for its move: don't chase it.${past}</div>`;
}

function alertHTML(a) {
  const isNew = Date.now() - new Date(a.time).getTime() < 15 * 60000;
  const ce = String(a.action).includes("CE");
  const kind = a.kind === "MOVE" ? `<span class="chip a" title="Fired on the live price, without waiting for a candle to close">⚡ Fast move</span>`
    : a.kind ? `<span class="chip" title="Fired when a 5-minute candle closed beyond the level">Breakout · ${esc(LEVEL_NAME[a.kind] || a.kind)}</span>` : "";
  return `<div class="alert ${isNew ? "new" : ""}" data-sym="${esc(a.underlying)}">
    <div class="row"><span class="chip ${ce ? "g" : "r"}">${esc(a.action)}</span>${kind}<span class="muted small">${timeIST(a.time)} IST · ${ago(a.time)}</span>${isNew ? `<span class="chip g">NEW</span>` : ""}</div>
    <div class="row" style="margin:8px 0 4px;flex-wrap:nowrap"><div class="big grow">${esc(a.trading_symbol)}</div>
      <button class="btn small" data-copy="${esc(a.trading_symbol)}" title="Copy the option symbol to search it in Groww">⧉ Copy</button></div>
    <div class="levels"><div class="lv e"><div class="k">Buy near</div><div class="v num">₹${fmt(a.entry)}</div></div>
      <div class="lv s"><div class="k">Stop-loss</div><div class="v num">₹${fmt(a.stop_loss)}</div></div>
      <div class="lv t"><div class="k">Target</div><div class="v num">₹${fmt(a.target)}</div></div></div>
    <div class="chips"><span class="chip">${fmt0(a.lots)} lot × ${fmt0(a.lot_size)}</span><span class="chip">Cost ≈ ${rupee(a.entry * a.lots * a.lot_size)}</span>
      <span class="chip r">Max loss ≈ ${rupee(a.risk_rupees)}</span><span class="chip a">Exit by ${esc(a.exit_by)}</span></div>
    <div class="small" style="color:#c9d1e6">${esc(a.reason)}</div></div>`;
}

function renderLive() {
  const el = $("#view-live"), L = S.live, st = S.status || {}, c = st.collector || {};
  if (!L) return;
  const sigs = L.signals || [];
  const past = L.is_today === false;
  const dayName = L.session ? new Date(L.session + "T12:00:00+05:30").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata" }) : "";
  const source = !c.running ? `<span class="down">Collector stopped</span> <button class="btn small" id="btn-start">Start</button>` :
    !L.market_open ? `Market closed. Opens 9:15 AM IST on trading days.${past ? ` Showing the last session (${esc(dayName)}).` : ""}` :
    c.updated ? `${c.symbols_live ?? 0} of ${c.symbols ?? "?"} symbols have fresh prices · source: ${c.feed_ok ? "streaming feed" : "polling every 5 s"}${c.chain_ok === false ? " · <span class='down'>option chain blocked by your plan</span>" : ""}` : "Starting…";
  const focusQ = document.activeElement && document.activeElement.id === "scan-q";
  const focusPx = document.activeElement && document.activeElement.id === "px-q";
  const pxSeg = (k, label) => `<button data-px="${k}" class="${(S.pxMode || "moves") === k ? "on" : ""}">${label}</button>`;
  const canNotify = CAN_NOTIFY;
  const deskOn = canNotify && Notification.permission === "granted" && pref("alertDesktop");
  el.innerHTML = `<div class="live-grid">
    <div><div class="panel-title"><h3>🔔 ${past ? "Last session's alerts" : "Alerts today"}</h3><div class="row"><span class="muted small">${sigs.length} alert${sigs.length === 1 ? "" : "s"}${past ? ` · ${esc(dayName)}` : ""}</span>
      <button class="btn small" id="btn-sound" title="Play a sound when a new alert arrives">${pref("alertSound") ? "🔊 Sound on" : "🔇 Sound off"}</button>
      ${canNotify ? `<button class="btn small" id="btn-desk" title="Show a desktop notification when a new alert arrives, even if this tab is in the background">${deskOn ? "🖥 Desktop alerts on" : "🖥 Desktop alerts off"}</button>` : ""}</div></div>
      ${sigs.length ? sigs.map(alertHTML).join("") : `<div class="panel empty"><div class="big">🔕</div>${L.market_open ? "No alert yet today. Alerts appear here automatically between 9:30 AM and 2:45 PM, with the exact option, premium, stop-loss and target. Watch the live prices meanwhile." :
        past ? `No breakout alerts in the last session (${esc(dayName)}). Alerts appear here on trading days between 9:30 AM and 2:45 PM.` :
        "The market is closed. Alerts appear here on trading days between 9:30 AM and 2:45 PM."}<div style="margin-top:12px"><button class="btn" data-goto="plan">See tomorrow's plan →</button></div></div>`}
      <div class="panel small muted" style="margin-top:10px">How alerts work: <b>⚡ Fast move</b> fires the moment an F&O stock is 3%, 5% or 7% away from yesterday's close (an index 1% or 2%), straight from the live price.
        <b>Breakout</b> fires when a 5-minute candle closes beyond the opening range (9:15–9:30), yesterday's high/low, or a tight 1-hour range.
        Both give the CE (up) or PE (down) to buy, with a premium stop-loss and a 2× target. Place the order yourself in Groww.</div></div>
    <div><div class="panel" style="margin-bottom:14px"><div class="panel-title"><h3>Status</h3></div><div>${source}</div></div>
      <div class="panel" style="margin-bottom:14px"><div class="panel-title"><h3>⚡ ${past ? "Prices · last session" : "Live prices"}</h3>
          <div class="row"><div class="seg" id="px-mode">${pxSeg("early", "🚀 Early movers")}${pxSeg("moves", "Biggest moves")}${pxSeg("up", "Gainers")}${pxSeg("down", "Losers")}${pxSeg("all", "All")}</div>
          <input type="search" id="px-q" placeholder="Find a symbol…" style="min-width:130px" value="${esc(S.pxQ || "")}"></div></div>
        <div class="muted small" id="px-note" style="margin-bottom:8px"></div>
        <div class="table-wrap" style="max-height:430px"><table class="rows px-table"><thead><tr><th>Symbol</th><th class="n">Price</th><th class="n">Change</th><th class="n" id="px-last">Day low – high</th></tr></thead><tbody id="px-body"></tbody></table></div>
        ${(S.pxMode || "moves") === "early" ? earlyHowHTML(L.early) : ""}</div>
      <div class="panel"><div class="panel-title"><h3>Option-chain scanner</h3><input type="search" id="scan-q" placeholder="Filter…" style="min-width:140px" value="${esc(S.scanQ)}"></div>
        ${(L.scanner || []).length ? `<div class="table-wrap" style="max-height:520px"><table><thead><tr><th>Symbol</th><th>Spot</th><th>PCR</th><th>Max pain</th><th>Put OI wall</th><th>Call OI wall</th><th>Updated</th></tr></thead>
          <tbody id="scan-body">${scannerRows(L.scanner, S.scanQ)}</tbody></table></div>` : `<div class="empty">Option data appears here during market hours.</div>`}</div></div></div>`;
  renderPrices();
  const pq = $("#px-q");
  if (pq) {
    pq.oninput = (e) => { S.pxQ = e.target.value; renderPrices(); };
    if (focusPx) { pq.focus(); pq.setSelectionRange(pq.value.length, pq.value.length); }
  }
  const pm = $("#px-mode");
  if (pm) pm.onclick = (e) => {
    const b = e.target.closest("[data-px]"); if (!b) return;
    const was = S.pxMode || "moves"; S.pxMode = b.dataset.px;
    if ((was === "early") !== (S.pxMode === "early")) return renderLive();
    pm.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); renderPrices();
  };
  const sq = $("#scan-q");
  if (sq) {
    sq.oninput = (e) => { S.scanQ = e.target.value; const b = $("#scan-body"); if (b) b.innerHTML = scannerRows(L.scanner, S.scanQ); };
    if (focusQ) { sq.focus(); sq.setSelectionRange(sq.value.length, sq.value.length); }
  }
  const bs = $("#btn-start"); if (bs) bs.onclick = () => collectorAction("start");
  const snd = $("#btn-sound"); if (snd) snd.onclick = () => { toggleSound(); renderLive(); };
  const dk = $("#btn-desk"); if (dk) dk.onclick = async () => { await toggleDesktop(); renderLive(); };
}

function scannerRows(rows, q) {
  q = (q || "").toUpperCase();
  return rows.filter((r) => !q || r.underlying.includes(q)).sort((a, b) => a.underlying.localeCompare(b.underlying)).map((r) => `<tr data-sym="${esc(r.underlying)}">
    <td><b>${esc(r.underlying)}</b></td><td class="n">${fmt(r.spot)}</td><td class="n ${r.pcr >= 1 ? "up" : "down"}">${fmt(r.pcr)}</td><td class="n">${fmt0(r.max_pain)}</td>
    <td class="n">${fmt0(r.support)}</td><td class="n">${fmt0(r.resistance)}</td><td class="muted">${timeIST(r.ts)}</td></tr>`).join("");
}

// ---------- drawer (symbol drill-down) ----------
let charts = [];
function hideDrawer() { $("#drawer").classList.remove("on"); $("#scrim").classList.remove("on"); document.body.classList.remove("locked"); charts.forEach((c) => c.remove()); charts = []; }
function closeDrawer() { hideDrawer(); if (history.state && history.state.drawer) history.back(); }
window.addEventListener("popstate", () => { if ($("#drawer").classList.contains("on")) hideDrawer(); });      // the phone's back button or swipe closes the details

async function openSymbol(sym) {
  if (!(history.state && history.state.drawer)) history.pushState({ drawer: true }, "");
  $("#drawer").classList.add("on"); $("#scrim").classList.add("on"); document.body.classList.add("locked");
  $("#drawer-title").innerHTML = `<span class="sym">${esc(sym)}</span>`;
  $("#drawer-body").innerHTML = `<div class="skeleton"></div>`;
  let d;
  try { d = await api("/api/symbol/" + encodeURIComponent(sym)); } catch (e) { $("#drawer-body").innerHTML = `<div class="empty"><div class="big">🔎</div>${esc(e.message)}</div>`; return; }
  const a = d.analysis || {}, f = d.fno, s = d.share, cm = d.commodity;
  const main = f || s || cm || {};
  const bull = f ? f.score >= 0 : s ? String(s.action).replace("Watch: ", "").startsWith("BUY") : cm ? cm.score >= 0 : (a.score || 0) >= 0;
  const last = d.daily.length ? d.daily[d.daily.length - 1] : null, prev = d.daily.length > 1 ? d.daily[d.daily.length - 2] : null;
  const chg = last && prev ? (last.close / prev.close - 1) * 100 : null;
  const lp = S.live && S.live.is_today && S.live.prices_basis === "prev_close" ? (S.live.prices || []).find((p) => p.symbol === sym && isNum(p.change_pct)) : null;
  $("#drawer-title").innerHTML = `<div class="row"><span class="sym">${esc(sym)}</span>${gradeBadge(main.grade || a.grade)}
    ${lp ? `<span class="num" style="font-size:16px">${fmt(lp.ltp)}</span><span class="${lp.change_pct >= 0 ? "up" : "down"}">${pct(lp.change_pct, 2)}</span><span class="chip g" style="padding:1px 6px;font-size:10px">LIVE</span>`
      : last ? `<span class="num" style="font-size:16px">${fmt(last.close)}</span><span class="${chg >= 0 ? "up" : "down"}">${pct(chg, 2)}</span>` : ""}
    ${s && s.type ? `<span class="chip ${s.type === "ETF" ? "p" : ""}">${esc(s.sme ? "SME stock" : s.type)}</span>` : ""}${f ? `<span class="chip b">F&O</span>` : ""}
    ${s && s.low_liquidity ? `<span class="chip a">💧 Thinly traded</span>` : ""}${s && s.penny ? `<span class="chip a">Penny</span>` : ""}${s && s.t2t ? `<span class="chip a">T2T · delivery only</span>` : ""}</div>`;
  const reasonsText = (f && f.reasons) || (s && s.reasons) || (cm && cm.reasons) || a.reasons;
  const R = splitReasons(reasonsText, bull);
  const html = [];
  if (d.skip && !f && !s && !cm) html.push(`<section class="panel" style="border-color:var(--amber)"><b>Not rated in the current plan</b><div class="small" style="margin-top:4px">${esc(cap(d.skip.reason))}.</div>
    <div class="muted small" style="margin-top:4px">The chart below shows the data we have. A rating needs at least 60 trading days of recent prices.</div></section>`);
  const em = lp && lp.early;
  if (em && isNum(em.score)) {
    const PART = { volume: "Volume pace", vs_nifty: "vs NIFTY", vwap: "VWAP", breakout: "Breakout", gap: "Gap", oi: "Futures OI", sector: "Sector peers", squeeze: "Squeeze before" };
    const up = em.dir === "UP";
    html.push(`<section class="panel" style="${em.flag ? `border-color:${up ? "var(--green)" : "var(--red)"}` : ""}"><h4>🚀 Early mover score: <span class="${up ? "up" : "down"}">${fmt0(em.score)}/100 ${up ? "▲ up" : "▼ down"}</span>
        ${em.flag ? `<span class="chip ${up ? "g" : "r"}">Early mover${em.flagged_at ? " since " + timeIST(em.flagged_at) : ""}</span>` : ""} ${vwapChip(em)}</h4>
      <div class="small muted" style="margin-bottom:6px">Worked out at ${timeIST(em.at)} IST from today's 5-minute candles. Higher = more of the signs big moves usually come with, so the stock is in play.
        It does not say which way it goes next: on past days flagged stocks kept going only about half the time. Not a buy or sell signal.</div>
      <ul class="small" style="margin:0 0 8px 18px;padding:0">${(em.why || []).map((w) => `<li>${esc(w)}</li>`).join("")}</ul>
      <div class="chips">${Object.entries(em.parts || {}).map(([k, v]) => `<span class="chip" title="points out of 100">${esc(PART[k] || k)} ${fmt(v, 0)}</span>`).join("")}</div></section>`);
  }
  if (f) html.push(fnoPlanBox(f));
  if (s) html.push(sharePlanBox(s));
  if (cm) html.push(comPlanBox(cm));
  if (d.signals && d.signals.length) html.push(`<section><h4>🔔 Alerts for ${esc(sym)}</h4>${d.signals.slice(0, 3).map(alertHTML).join("")}</section>`);
  html.push(`<section><div class="row"><h4 class="grow" style="margin:0">📈 Chart</h4><div class="seg" id="tf"><button data-tf="d" class="on">Daily</button>${d.intraday.length ? `<button data-tf="i">${d.intraday_is_today === false ? "Last session (1 min)" : "Today (1 min)"}</button>` : ""}</div></div>
    <div class="legend"><span><i style="background:#f5a524"></i>EMA 20</span><span><i style="background:#a78bfa"></i>EMA 50</span><span><i style="background:#93b7ff"></i>Entry</span><span><i style="background:#f05252"></i>Stop-loss</span><span><i style="background:#22c55e"></i>Target</span><span><i style="background:#64748b"></i>Support / resistance</span></div>
    <div class="chart" id="chart-main"></div></section>`);
  html.push(`<section class="two"><div class="panel"><h4>✅ Why it's recommended</h4><ul class="why">${(R.why.length ? R.why : ["Few supporting signals"]).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
    <div class="panel"><h4>⚠️ What could go wrong</h4><ul class="why">${(R.risk.length || R.notes.length ? [...R.risk, ...R.notes] : ["No major warning signs"]).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div></section>`);
  if (d.strategies && d.strategies.length) html.push(strategySection(sym, d.strategies, d.strategies_meta || {}));
  if (f || d.chain.length || d.chain_summary) html.push(oiSection(f, d));
  if (d.daily.length) html.push(indicatorSection(a));
  $("#drawer-body").innerHTML = html.join("");
  const lv = levelsFor(f, s, cm, a, bull);
  drawDaily($("#chart-main"), d.daily, lv);
  const tf = $("#tf");
  if (tf) tf.onclick = (e) => { const b = e.target.closest("button"); if (!b) return; $$("button", tf).forEach((x) => x.classList.toggle("on", x === b)); charts.forEach((c) => c.remove()); charts = [];
    b.dataset.tf === "d" ? drawDaily($("#chart-main"), d.daily, lv) : drawIntraday($("#chart-main"), d.intraday, lv); };
}

// ---------- 📐 the 23 classic strategies (algo-strategies/, run after each plan build) ----------
S.sf = { side: "all", strat: "", q: "", sumSort: "beat_bh" };
async function loadStrategies() {
  try { S.strat = await api("/api/strategies"); } catch (e) { S.strat = { error: e.message }; }
  if (S.tab === "strategies") renderStrategies();
}
const fr = (v, d = 1) => (isNum(v) ? pct(Number(v) * 100, d) : "–");          // fraction -> "+12.3%"
const frCell = (v, d = 1) => `<td class="n ${isNum(v) ? (v >= 0 ? "up" : "down") : ""}">${fr(v, d)}</td>`;
const sigChip = (v) => (v === 1 ? `<span class="chip g">▲ Buy</span>` : v === -1 ? `<span class="chip r">▼ Sell / exit</span>` : "");
const shortDate = (iso) => (iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "");
function costText(m) { const c = (Number(m.commission_bps) || 0) + (Number(m.slippage_bps) || 0); return `${fmt(c / 100, 2)}% a side`; }

function renderStrategies() {
  const el = $("#view-strategies"), D = S.strat;
  if (!el || !D) return;
  if (D.error) { el.innerHTML = `<div class="panel empty"><div class="big">📐</div>${esc(D.error)}</div>`; return; }
  const m = D.meta || {}, f = S.sf;
  if (!D.enabled) { el.innerHTML = `<div class="panel empty"><div class="big">📐</div>The classic strategies are switched off (<code>strategies: enabled: false</code> in config.yaml).</div>`; return; }
  if (!m.symbols) {
    el.innerHTML = `<div class="panel empty"><div class="big">📐</div><p>No strategy results yet. They are worked out at the end of each plan build
      (by itself after 3:35 PM, or <a href="#" data-goto="plan">🗓 Tomorrow's plan</a> → <b>Build / refresh now</b>).</p></div>`;
    return;
  }
  const fresh = D.fresh || [], summ = D.summary || [];
  const buys = fresh.filter((r) => r.signal === 1).length, sells = fresh.length - buys;
  const head = `<div class="panel" style="margin-bottom:14px">
      <div class="panel-title"><h3>📐 The 23 classic strategies on your ${m.universe === "all" ? "stocks and indices" : "F&O stocks and indices"}</h3>
        <span class="muted small">${D.built_at ? "Worked out " + esc(String(D.built_at).slice(0, 16).replace("T", " ")) + " IST with the plan for " + esc(D.plan_date) : ""}</span></div>
      <div class="stats">
        <div class="stat"><div class="k">Symbols tested</div><div class="v">${fmt0(m.symbols)}</div></div>
        <div class="stat" title="Signals at the last daily close"><div class="k">New buy signals</div><div class="v up">${fmt0(buys)}</div></div>
        <div class="stat"><div class="k">New sell / exit signals</div><div class="v down">${fmt0(sells)}</div></div>
        <div class="stat" title="The test starts after ${fmt0(m.warmup_bars)} days of indicator warm-up"><div class="k">Tested on</div><div class="v" style="font-size:15px">${esc(shortDate(m.from_date))} → ${esc(shortDate(m.to_date))}</div></div>
        <div class="stat" title="Brokerage, STT, fees and slippage, charged when buying and again when selling"><div class="k">Costs</div><div class="v" style="font-size:15px">${costText(m)}</div></div>
      </div>
      <div class="small" style="margin-top:10px">Classic indicator rules (RSI, MACD, Bollinger Bands, SuperTrend …) run on each symbol's daily candles at the last close.
        A <b>buy</b> means the rule turned bullish today; <b>sell / exit</b> means it turned bearish, so get out or stay out: these rules only ever hold the stock or stay in cash, they never go short.
        Each signal shows how that same rule did on that same symbol since ${esc(shortDate(m.from_date))}, buying at the <b>next day's open</b>, after costs, next to simply holding it.</div>
      <div class="muted small" style="margin-top:6px">About ${fmt0(m.median_bars)} trading days per symbol is a short test, so treat these as a second opinion next to the plan, not proof. Guidance only: you place every trade yourself.</div>
    </div>`;
  const strats = summ.map((r) => `<option value="${esc(r.strategy)}" ${f.strat === r.strategy ? "selected" : ""}>${esc(r.number + ". " + r.title)}</option>`).join("");
  const filters = `<div class="filters" style="position:static">
      <div class="seg" id="sf-side">${[["all", "All", fresh.length], ["buy", "▲ Buys", buys], ["sell", "▼ Sells / exits", sells]].map(([k, l, n]) => `<button data-s="${k}" class="${f.side === k ? "on" : ""}">${l}<span class="count">${fmt0(n)}</span></button>`).join("")}</div>
      <select id="sf-strat"><option value="">Every strategy</option>${strats}</select>
      <input type="search" id="sf-q" placeholder="Symbol…" value="${esc(f.q)}" autocomplete="off">
    </div>`;
  el.innerHTML = head + `<h3 style="margin:4px 0 8px">New signals at the last close</h3>` + filters + `<div id="sf-list"></div>` +
    `<h3 style="margin:22px 0 8px">Which strategies have worked on these symbols</h3><div id="sf-summary"></div>`;
  $("#sf-side").onclick = (e) => { const b = e.target.closest("button"); if (b) { f.side = b.dataset.s; renderStrategies(); } };
  $("#sf-strat").onchange = (e) => { f.strat = e.target.value; renderStrategyList(); };
  $("#sf-q").oninput = (e) => { f.q = e.target.value; renderStrategyList(); };
  renderStrategyList();
  renderStrategySummary();
}

function renderStrategyList() {
  const D = S.strat, f = S.sf, q = f.q.trim().toUpperCase();
  const v = (D.fresh || []).filter((r) => (f.side === "all" || (f.side === "buy" ? r.signal === 1 : r.signal === -1)) &&
    (!f.strat || r.strategy === f.strat) && (!q || String(r.symbol).includes(q)));
  const el = $("#sf-list");
  if (!v.length) { el.innerHTML = `<div class="panel empty small">${(D.fresh || []).length ? "No signals match these filters." : "None of the strategies changed its mind at the last close."}</div>`; return; }
  el.innerHTML = `<div class="table-wrap" style="max-height:560px"><table><thead><tr><th>Symbol</th><th>Signal</th><th>Strategy</th><th>Close</th>
      <th title="Trades this strategy made on this symbol in the test">Trades</th><th>Win rate</th><th title="This strategy on this symbol, after costs">Strategy return</th><th title="Buying on the first test day and holding">Holding it</th>
      <th title="How many of the 23 strategies are in a long position on this symbol now">Long now</th></tr></thead><tbody>
    ${v.map((r) => `<tr data-sym="${esc(r.symbol)}"><td><b>${esc(r.symbol)}</b></td><td>${sigChip(r.signal)}</td><td>${esc(r.title)}</td><td class="n">${fmt(r.close)}</td>
      <td class="n">${fmt0(r.trades)}</td><td class="n">${isNum(r.win_rate) ? fmt0(r.win_rate * 100) + "%" : "–"}</td>${frCell(r.total_return)}${frCell(r.bh_return)}
      <td class="n">${fmt0(r.long_count)}<span class="muted">/${fmt0(r.tested)}</span></td></tr>`).join("")}</tbody></table></div>
    <div class="muted small" style="margin-top:6px">Click a row for the symbol's full breakdown, with all 23 strategies.</div>`;
}

const SUM_SORTS = { beat_bh: "Beat holding most often", median_return: "Best typical return", win_rate: "Highest win rate", number: "Catalogue order" };
function renderStrategySummary() {
  const D = S.strat, f = S.sf, key = f.sumSort;
  const rows = (D.summary || []).slice().sort((a, b) => (key === "number" ? a.number - b.number : (Number(b[key]) || -1e9) - (Number(a[key]) || -1e9)));
  const m = D.meta || {};
  $("#sf-summary").innerHTML = `<div class="filters" style="position:static;margin-top:0"><select id="sf-sumsort">${Object.entries(SUM_SORTS).map(([k, l]) => `<option value="${k}" ${k === key ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="muted small">Each strategy on each of the ${fmt0(m.symbols)} symbols, ${esc(shortDate(m.from_date))} → ${esc(shortDate(m.to_date))}, bought at the next open, after costs. Click a row to see its signals above.</span></div>
    <div class="table-wrap"><table><thead><tr><th>Strategy</th><th>Type</th><th title="Share of symbols where the strategy made more than holding the stock">Beat holding</th>
      <th title="Middle result across the symbols">Typical return</th><th title="Typical return from holding the same symbols">Holding</th><th>Win rate</th><th>Trades</th>
      <th title="Share of days in a position">Time in market</th><th>Long now</th><th>Today</th></tr></thead><tbody>
    ${rows.map((r) => `<tr data-strat="${esc(r.strategy)}"><td><b>${esc(r.title)}</b> <span class="muted small">#${r.number}</span></td><td class="small muted">${esc(r.category)}</td>
      <td><div class="row"><div class="bar" style="width:90px"><i style="width:${(r.beat_bh || 0) * 100}%;background:${r.beat_bh >= 0.5 ? "var(--green)" : "var(--amber)"}"></i></div>${fmt0((r.beat_bh || 0) * 100)}%</div></td>
      ${frCell(r.median_return)}${frCell(r.median_bh_return)}<td class="n">${isNum(r.win_rate) ? fmt0(r.win_rate * 100) + "%" : "–"}</td><td class="n">${fmt0(r.trades)}</td>
      <td class="n">${fmt0((r.exposure || 0) * 100)}%</td><td class="n">${fmt0(r.long_now)}</td>
      <td>${r.buys_today ? `<span class="chip g">▲ ${r.buys_today}</span>` : ""} ${r.sells_today ? `<span class="chip r">▼ ${r.sells_today}</span>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
  $("#sf-sumsort").onchange = (e) => { f.sumSort = e.target.value; renderStrategySummary(); };
  $("#sf-summary tbody").onclick = (e) => {
    const tr = e.target.closest("tr[data-strat]"); if (!tr) return;
    f.strat = tr.dataset.strat; f.side = "all"; renderStrategies();
    $("#sf-list").scrollIntoView({ behavior: "smooth", block: "start" });
  };
}

function strategySection(sym, rows, m) {
  const long = rows.filter((r) => r.position === 1).length;
  const today = rows.filter((r) => r.signal !== 0);
  const now = (r) => {
    if (!r.last_signal) return `<span class="muted">No signal yet</span>`;
    const when = `since ${esc(shortDate(r.last_signal_date))}`;
    return r.position === 1 ? `<span class="up">Long</span> ${when}${isNum(r.open_trade_return) ? ` <span class="${r.open_trade_return >= 0 ? "up" : "down"}">(${fr(r.open_trade_return)})</span>` : ""}`
      : `<span class="muted">Out</span> ${when}`;
  };
  return `<section><h4>📐 Classic strategies: <b>${long} of ${rows.length}</b> long now${today.length ? ` · ${today.filter((r) => r.signal === 1).length} buy, ${today.filter((r) => r.signal === -1).length} sell today` : ""}</h4>
    <div class="small muted" style="margin-bottom:6px">Where each classic indicator rule stands on ${esc(sym)} at the last close, and how it did on ${esc(sym)} since ${esc(shortDate(m.from_date || (rows[0] && rows[0].from_date)))}:
      bought at the next day's open, ${costText(m)} costs, next to holding ${esc(sym)} (${fr(rows[0] && rows[0].bh_return)}). These rules hold the stock or cash, never short. A short test: a second opinion, not proof.</div>
    <div class="table-wrap" style="max-height:420px"><table><thead><tr><th>Strategy</th><th>Now</th><th>Today</th><th>Trades</th><th>Win rate</th><th>Return</th></tr></thead><tbody>
    ${rows.map((r) => `<tr style="cursor:default"><td>${esc(r.title)}</td><td class="small">${now(r)}</td><td>${sigChip(r.signal)}</td><td class="n">${fmt0(r.trades)}</td>
      <td class="n">${isNum(r.win_rate) ? fmt0(r.win_rate * 100) + "%" : "–"}</td>${frCell(r.total_return)}</tr>`).join("")}</tbody></table></div>
    <div class="muted small" style="margin-top:6px">All signals on every stock: the <a href="#" data-goto="strategies">📐 Strategies</a> tab.</div></section>`;
}

function levelsFor(f, s, cm, a, bull) {
  const L = [];
  const add = (price, color, title, dashed = true) => isNum(price) && L.push({ price: Number(price), color, title, dashed });
  if (f) { add(bull ? f.buy_ce_above : f.buy_pe_below, "#93b7ff", "Entry"); add(bull ? f.ce_exit_if_below : f.pe_exit_if_above, "#f05252", "Stop"); add(bull ? f.ce_spot_target : f.pe_spot_target, "#22c55e", "Target"); }
  else if (s) { add(s.entry, "#93b7ff", "Entry"); add(s.stop_loss, "#f05252", "Stop"); add(s.target, "#22c55e", "Target"); }
  else if (cm) { add(bull ? cm.buy_above : cm.sell_below, "#93b7ff", "Entry"); add(bull ? cm.buy_exit_below : cm.sell_exit_above, "#f05252", "Stop"); add(bull ? cm.buy_target : cm.sell_target, "#22c55e", "Target"); }
  add(a.support, "#64748b", "Support"); add(a.resistance, "#64748b", "Resistance");
  return L;
}

function chartBase(el) {
  const C = LightweightCharts.createChart(el, {
    autoSize: true, handleScroll: { vertTouchDrag: false }, layout: { background: { color: "#0d1426" }, textColor: "#8b96b3", fontSize: 11 },
    grid: { vertLines: { color: "#161f36" }, horzLines: { color: "#161f36" } }, rightPriceScale: { borderColor: "#22304f" },
    timeScale: { borderColor: "#22304f" }, crosshair: { mode: 0 }, localization: { priceFormatter: (p) => fmt(p) },
  });
  charts.push(C);
  return C;
}
function addLevels(series, levels) {
  levels.forEach((l) => series.createPriceLine({ price: l.price, color: l.color, lineWidth: 1, lineStyle: l.dashed ? 2 : 0, axisLabelVisible: true, title: l.title }));
}
function drawDaily(el, rows, levels) {
  if (!rows.length) { el.innerHTML = `<div class="empty">No daily data yet.</div>`; return; }
  el.innerHTML = "";
  const C = chartBase(el);
  const cs = C.addCandlestickSeries({ upColor: "#22c55e", downColor: "#f05252", wickUpColor: "#22c55e", wickDownColor: "#f05252", borderVisible: false });
  cs.setData(rows.map((r) => ({ time: r.time, open: r.open, high: r.high, low: r.low, close: r.close })));
  const vol = C.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", color: "#2a3a60", lastValueVisible: false, priceLineVisible: false });
  C.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  vol.setData(rows.filter((r) => isNum(r.volume)).map((r) => ({ time: r.time, value: r.volume, color: r.close >= r.open ? "rgba(34,197,94,.35)" : "rgba(240,82,82,.35)" })));
  C.addLineSeries({ color: "#f5a524", lineWidth: 1, priceLineVisible: false, lastValueVisible: false }).setData(rows.filter((r) => isNum(r.ema20)).map((r) => ({ time: r.time, value: r.ema20 })));
  C.addLineSeries({ color: "#a78bfa", lineWidth: 1, priceLineVisible: false, lastValueVisible: false }).setData(rows.filter((r) => isNum(r.ema50)).map((r) => ({ time: r.time, value: r.ema50 })));
  addLevels(cs, levels);
  C.timeScale().setVisibleLogicalRange({ from: Math.max(0, rows.length - 120), to: rows.length + 3 });
}
function drawIntraday(el, rows, levels) {
  el.innerHTML = "";
  const C = chartBase(el);
  C.applyOptions({ timeScale: { timeVisible: true, secondsVisible: false } });
  const cs = C.addCandlestickSeries({ upColor: "#22c55e", downColor: "#f05252", wickUpColor: "#22c55e", wickDownColor: "#f05252", borderVisible: false });
  // shift to IST so the axis shows Indian market time
  cs.setData(rows.map((r) => ({ time: Math.floor(new Date(r.start).getTime() / 1000) + 19800, open: r.open, high: r.high, low: r.low, close: r.close })));
  addLevels(cs, levels.filter((l) => l.title !== "Support" && l.title !== "Resistance"));
  C.timeScale().fitContent();
}

function steps(list) { return `<ol class="steps">${list.map((x) => `<li>${x}</li>`).join("")}</ol>`; }

function fnoPlanBox(f) {
  const bull = f.score >= 0, side = bull ? "CE (call)" : "PE (put)";
  const e = bull ? f.buy_ce_above : f.buy_pe_below, st = bull ? f.ce_exit_if_below : f.pe_exit_if_above, t = bull ? f.ce_spot_target : f.pe_spot_target;
  const none = f.bias === "No clear edge";
  return `<section class="plan-box"><h4 style="margin:0 0 6px">🎯 Options plan for the next session ${none ? `<span class="chip">No clear edge: watch only</span>` : ""}</h4>
    ${steps([`Wait until <b>9:30 AM</b> (let the opening noise settle).`,
      `If <b>${esc(f.underlying)}</b> trades <b>${bull ? "above" : "below"} ${fmt(e)}</b>, buy the at-the-money <b>${side}</b>${f.lot_size ? ` (1 lot = ${fmt0(f.lot_size)} units${isNum(f.est_lot_cost) ? `, about ${rupee(f.est_lot_cost)}` : ""})` : ""}.`,
      `<b>Exit</b> if ${esc(f.underlying)} goes ${bull ? "back below" : "back above"} <b>${fmt(st)}</b>: the idea is wrong.`,
      `<b>Take profit</b> near <b>${fmt(t)}</b> (2× the risk), or exit by 3:10 PM.`,
      `No cross, no trade. Skipping is also a decision.`])}
    ${f.spread ? `<div class="chip b" style="white-space:normal;margin-top:6px">Lower-cost alternative: ${esc(f.spread)} · max loss ${rupee(f.spread_max_loss)} · max profit ${rupee(f.spread_max_profit)}</div>` : ""}
    <div class="levels" style="margin-top:10px"><div class="lv e"><div class="k">Entry (${esc(f.underlying)} crosses)</div><div class="v">${fmt(e)}</div></div>
      <div class="lv s"><div class="k">Stop-loss</div><div class="v">${fmt(st)}</div></div><div class="lv t"><div class="k">Target</div><div class="v">${fmt(t)}</div></div></div></section>`;
}
function sharePlanBox(s) {
  const a = String(s.action), watch = a.startsWith("Watch"), bull = a.replace("Watch: ", "").startsWith("BUY");
  const warn = [s.low_liquidity ? `thinly traded (about ₹${fmt(s.turnover_cr, 1)} cr a day): use a limit order, fills can be poor` : "",
    s.penny ? "penny stock: prices jump erratically; keep the size small" : "",
    s.sme ? `SME stock: trades in lots of ${fmt0(s.lot)} shares` : ""].filter(Boolean);
  let stepsList;
  if (s.t2t && !bull) {
    stepsList = [`Bearish, but this is a <b>trade-for-trade</b> stock (series ${esc(s.series)}): delivery only, so it can't be sold short or traded intraday.`,
      `If you hold it, consider exiting if it falls below <b>${fmt(s.entry)}</b>. Otherwise, avoid it.`];
  } else if (s.t2t) {
    stepsList = [`After <b>9:30 AM</b>, buy <b>${fmt0(s.qty)} shares</b> if the price goes above <b>${fmt(s.entry)}</b>. <b>Delivery only</b> (series ${esc(s.series)}): you can't sell the same day.`,
      `From the next session, exit if it falls to <b>${fmt(s.stop_loss)}</b> (about <b>${rupee(s.risk_rupees)}</b> loss, but a gap can make it bigger).`,
      `Target <b>${fmt(s.target)}</b>: about <b>${rupee(Math.abs(s.target - s.entry) * s.qty)}</b> profit (2× the risk).`];
  } else {
    stepsList = [`After <b>9:30 AM</b>, ${bull ? "buy" : "sell (intraday only, square off the same day)"} <b>${fmt0(s.qty)} shares</b> if the price ${bull ? "goes above" : "falls below"} <b>${fmt(s.entry)}</b>.`,
      `Stop-loss at <b>${fmt(s.stop_loss)}</b>: if hit, you lose about <b>${rupee(s.risk_rupees)}</b> (your risk per trade).`,
      `Target <b>${fmt(s.target)}</b>: about <b>${rupee(Math.abs(s.target - s.entry) * s.qty)}</b> profit (2× the risk).`];
  }
  return `<section class="plan-box" style="margin-top:12px"><h4 style="margin:0 0 6px">🏦 Share plan ${watch ? `<span class="chip">${s.t2t && !bull ? "Watch: can't be shorted (delivery only)" : "Watch: weaker evidence"}</span>` : ""}</h4>
    ${steps(stepsList)}
    ${warn.length ? `<div class="chip a" style="white-space:normal;margin-top:6px">⚠️ ${warn.map(esc).join(" · ")}</div>` : ""}
    <div class="kv" style="margin-top:10px"><div><span>Quantity</span><b>${fmt0(s.qty)}</b></div><div><span>Money needed</span><b>${rupee(s.capital_used)}</b></div>
      <div><span>Risk per share</span><b>₹${fmt(s.risk_per_share)}</b></div><div><span>Avg daily value</span><b>${isNum(s.turnover_cr) ? "₹" + fmt(s.turnover_cr, 1) + " cr" : "–"}</b></div>
      <div><span>vs NIFTY (20 d)</span><b>${pct(s.rs_vs_nifty_20d)}</b></div><div><span>Patterns</span><b>${esc(s.patterns || "none")}</b></div></div></section>`;
}
function comPlanBox(c) {
  const bull = c.score >= 0;
  return `<section class="plan-box"><h4 style="margin:0 0 6px">🛢 ${esc(c.contract)} (expiry ${esc(c.expiry)}, lot ${esc(c.lot_size)})</h4>
    ${steps([`${bull ? "Buy" : "Sell"} if it ${bull ? "goes above" : "falls below"} <b>${fmt(bull ? c.buy_above : c.sell_below)}</b>.`,
      `Exit if it goes ${bull ? "back below" : "back above"} <b>${fmt(bull ? c.buy_exit_below : c.sell_exit_above)}</b>.`,
      `Target <b>${fmt(bull ? c.buy_target : c.sell_target)}</b>. Place the order in the Groww app (MCX isn't available in the API).`])}</section>`;
}

function oiSection(f, d) {
  const kv = [];
  const k = (label, v, cls = "") => kv.push(`<div><span>${label}</span><b class="${cls}">${v}</b></div>`);
  if (f) {
    k("Put-call ratio", fmt(f.pcr), f.pcr >= 1 ? "up" : isNum(f.pcr) ? "down" : ""); k("PCR change", isNum(f.pcr_change) ? (f.pcr_change > 0 ? "+" : "") + fmt(f.pcr_change) : "–");
    k("Max pain", fmt0(f.max_pain)); k("Call OI wall (resistance)", fmt0(f.call_oi_wall), "down"); k("Put OI wall (support)", fmt0(f.put_oi_wall), "up");
    k("ATM IV", isNum(f.atm_iv) ? fmt(f.atm_iv, 1) + "%" : "–"); k("IV percentile", isNum(f.iv_percentile) ? fmt0(f.iv_percentile) : "–");
    k("Futures", esc(f.futures_buildup || "–")); k("Futures OI change", pct(f["futures_oi_change_%"])); k("Futures premium", pct(f["futures_premium_%"], 2));
  }
  const cs = d.chain_summary;
  if (cs) { k("Live spot", fmt(cs.spot)); k("Live PCR", fmt(cs.pcr)); k("Live max pain", fmt0(cs.max_pain)); }
  let bars = "";
  if (d.chain.length) {
    const by = {};
    d.chain.forEach((r) => { (by[r.strike] = by[r.strike] || {})[r.side] = r; });
    const strikes = Object.keys(by).map(Number).sort((a, b) => b - a);
    const spot = cs ? cs.spot : f ? f.close : null;
    const atm = isNum(spot) ? strikes.reduce((a, b) => (Math.abs(b - spot) < Math.abs(a - spot) ? b : a), strikes[0]) : null;
    const mx = Math.max(1, ...d.chain.map((r) => r.oi || 0));
    bars = `<div class="row small muted" style="justify-content:space-between;margin:10px 0 4px"><span>◀ Call OI (sellers' resistance)</span><span>Strike</span><span>Put OI (sellers' support) ▶</span></div>
      <div class="oi-bars">${strikes.map((s) => { const c = by[s].CE || {}, p = by[s].PE || {};
        return `<div class="c" style="width:${((c.oi || 0) / mx) * 100}%" title="CE ${fmt0(c.oi)} OI · ₹${fmt(c.ltp)}"></div><div class="k ${s === atm ? "atm" : ""}">${fmt0(s)}</div><div class="p" style="width:${((p.oi || 0) / mx) * 100}%" title="PE ${fmt0(p.oi)} OI · ₹${fmt(p.ltp)}"></div>`; }).join("")}</div>
      <div class="muted small" style="margin-top:6px">Option chain snapshot ${esc(String(d.chain[0].ts).slice(0, 16).replace("T", " "))} · expiry ${esc(d.chain[0].expiry)}. ${TOUCH ? "Tap" : "Hover"} a bar for OI and premium.</div>`;
  }
  return `<section class="panel"><h4>📊 Options & open interest</h4>${f && f.oi_view ? `<div class="small" style="margin-bottom:8px">${esc(cap(f.oi_view))}</div>` : ""}<div class="kv">${kv.join("")}</div>${bars}</section>`;
}

function indicatorSection(a) {
  if (!a || !isNum(a.close)) return "";
  const it = [
    ["Trend (daily / weekly)", `${esc(a.trend_daily)} / ${esc(a.trend_weekly)}`], ["Supertrend", esc(a.supertrend)], ["ADX (trend strength)", fmt0(a.adx)],
    ["RSI (momentum)", fmt0(a.rsi)], ["MACD histogram", fmt(a.macd_hist)], ["Stochastic %K", fmt0(a.stoch_k)], ["Money flow (MFI)", fmt0(a.mfi)],
    ["Chaikin money flow", fmt(a.cmf)], ["ATR (daily range)", fmt(a.atr_pct, 1) + "%"], ["Bollinger width", fmt(a.bb_width_pct, 1) + "%"],
    ["Volume vs average", isNum(a.vol_ratio) ? fmt(a.vol_ratio, 1) + "×" : "–"], ["vs NIFTY 20 d / 60 d", `${pct(a.rs20)} / ${pct(a.rs60)}`],
    ["EMA 20 / 50", `${fmt(a.ema20)} / ${fmt(a.ema50)}`], ["20-day VWAP", fmt(a.vwap20)], ["52-week high", fmt(a.high_52w)], ["52-week low", fmt(a.low_52w)],
    ["Support", fmt(a.support)], ["Resistance", fmt(a.resistance)], ["Candle patterns", esc(a.patterns || "none")], ["Score", (a.score > 0 ? "+" : "") + fmt0(a.score) + " / 100"]];
  return `<section class="panel"><h4>🔬 All indicators</h4><div class="kv">${it.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join("")}</div></section>`;
}

// ---------- logs ----------
async function loadLogs(force) {
  const el = $("#view-logs");
  if (!force && S.logF.pause && S.logs.length && el.childElementCount) return;     // paused: keep the page still
  let rows;
  try { rows = (await api("/api/logs?limit=1500")).rows; } catch (e) { rows = S.logs || []; }
  const key = rows.length + "|" + (rows[0] ? rows[0].time + rows[0].message : "");
  if (!force && key === S.logsKey && el.childElementCount) return;
  const sel = window.getSelection ? window.getSelection() : null;
  if (!force && sel && String(sel) && el.contains(sel.anchorNode)) return;          // don't wipe text being copied
  S.logsKey = key; S.logs = rows;
  renderLogs();
}
function renderLogs() {
  const el = $("#view-logs"), F = S.logF;
  const q = F.q.toLowerCase();
  const v = S.logs.filter((r) => F.levels.has(r.level) && (F.src === "all" || r.source === F.src) && (!q || r.message.toLowerCase().includes(q)));
  const n = (lvl) => S.logs.filter((r) => r.level === lvl).length;
  const lastErr = S.logs.find((r) => r.level === "ERROR");
  const keepQ = document.activeElement && document.activeElement.id === "log-q";
  el.innerHTML = `<div class="filters">
      <span id="lv">${[["INFO", "🔵 Info"], ["WARNING", "🟠 Warnings"], ["ERROR", "🔴 Errors"], ["SIGNAL", "📣 Signals"]].map(([k, l]) => `<span class="chip toggle ${F.levels.has(k) ? "" : "off"}" data-l="${k}">${l} ${n(k)}</span>`).join(" ")}</span>
      <select id="log-src"><option value="all">All sources</option><option>Collector</option><option>Plan builder</option><option>Alert test</option><option>Early mover test</option></select>
      <input type="search" id="log-q" placeholder="Search e.g. NIFTY, failed, plan" value="${esc(F.q)}">
      <button class="btn small" id="log-pause">${F.pause ? "▶ Resume" : "⏸ Pause"}</button><span class="muted small">Newest first · refreshes every 5 s</span></div>
    ${lastErr ? `<div class="panel" style="border-color:var(--red);margin-bottom:12px"><b>Latest error</b> <span class="muted small">${esc(lastErr.time)} · ${esc(lastErr.source)}</span><div class="log m" style="margin-top:6px;white-space:pre-wrap">${esc(lastErr.message)}</div></div>` : ""}
    <div class="panel log" style="padding:0">${v.slice(0, 600).map((r) => `<div class="r ${r.level}"><span class="muted">${esc(r.time)}</span><span class="muted">${esc(r.source)}</span><span>${{ INFO: "Info", WARNING: "Warning", ERROR: "Error", SIGNAL: "📣 Signal" }[r.level]}</span><span class="m">${esc(r.message)}</span></div>`).join("") || `<div class="empty">No log lines yet.</div>`}</div>`;
  $("#log-src").value = F.src;
  $("#lv").onclick = (e) => { const c = e.target.closest(".chip"); if (c) { F.levels.has(c.dataset.l) ? F.levels.delete(c.dataset.l) : F.levels.add(c.dataset.l); renderLogs(); } };
  $("#log-src").onchange = (e) => { F.src = e.target.value; renderLogs(); };
  $("#log-q").oninput = (e) => { F.q = e.target.value; renderLogs(); };
  $("#log-pause").onclick = () => { F.pause = !F.pause; F.pause ? renderLogs() : loadLogs(true); };
  if (keepQ) { const i = $("#log-q"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }
}

// ---------- health ----------
async function renderHealth(poll) {
  const el = $("#view-health");
  if (!poll) { try { S.health = await api("/api/health"); } catch (e) { S.health = { results: [] }; } }
  const H = S.health || { results: [] };
  const ic = { ok: "✅", warn: "🟡", fail: "❌" };
  el.innerHTML = `<div class="panel" style="margin-bottom:14px"><div class="panel-title"><h3>🩺 Health check</h3>
      <button class="btn primary" id="hc-run" ${H.running ? "disabled" : ""}>${H.running ? "Checking… (about 15 s)" : "Run health check"}</button></div>
      <div class="muted">Tests every Groww feature this tool needs on <b>your</b> account (login, instrument list, live prices, daily candles, option chain,
      streaming feed, background collector) and tells you in plain words what to fix. Nothing is traded.</div>
      ${H.finished ? `<div class="muted small" style="margin-top:6px">Last run ${esc(String(H.finished).slice(0, 16).replace("T", " "))} IST</div>` : ""}</div>
    ${(H.results || []).length ? `<div class="panel" style="padding:0">${H.results.map((r) => `<div class="hc"><div class="ic">${ic[r.status] || "•"}</div><div><b>${esc(r.name)}</b><div class="muted">${esc(r.detail)}</div>${r.fix && r.status !== "ok" ? `<div class="fix">→ ${esc(r.fix)}</div>` : ""}</div></div>`).join("")}</div>` : H.running ? `<div class="skeleton"></div>` : ""}`;
  el.insertAdjacentHTML("beforeend", `<div class="panel" style="margin-top:14px"><div class="panel-title"><h3>🧾 Diagnostic report</h3>
      <div class="row"><button class="btn" id="dg-copy" ${S.diag ? "" : "disabled"}>⧉ Copy report</button><button class="btn primary" id="dg-run">Create report</button></div></div>
      <div class="muted">Explains why symbols are missing from the plan, what Groww's data looks like on your account and which trades drive the track record.
      It contains no keys or account details, so you can copy it and send it to support.</div>
      ${S.diag ? `<pre class="log" style="white-space:pre-wrap;margin-top:10px;max-height:60vh;overflow:auto">${esc(S.diag)}</pre>` : ""}</div>`);
  $("#dg-run").onclick = async () => { const b = $("#dg-run"); b.disabled = true; b.textContent = "Working… (about 20 s)";
    try { S.diag = (await api("/api/diagnose")).text; } catch (e) { S.diag = "Could not create the report: " + e.message; } renderHealth(true); };
  $("#dg-copy").onclick = () => copyText(S.diag || "", "Report copied. Paste it in the chat.");
  $("#hc-run").onclick = async () => { S.health = await api("/api/health", { method: "POST" }); renderHealth(true); waitHealth(); };
  if (H.running) waitHealth();
}
let hcTimer = null;
function waitHealth() {
  clearTimeout(hcTimer);
  hcTimer = setTimeout(async () => { S.health = await api("/api/health"); if (S.tab === "health") renderHealth(true); if (S.health.running) waitHealth(); }, 1500);
}

// ---------- 🧾 paper trading: simulated trades on the alerts (nothing here sends an order) ----------
let ptTimer = null, paperCharts = [];
const PLEVELS = [["ORB", "Opening range"], ["PDH", "Yesterday's high"], ["PDL", "Yesterday's low"], ["RANGE", "Tight 1-hour range"], ["MOVE", "Fast move"]];
const pnlCls = (v) => (Number(v) > 0.5 ? "up" : Number(v) < -0.5 ? "down" : "");
const rText = (v) => (isNum(v) ? (v >= 0 ? "+" : "") + fmt(v) + "R" : "–");

async function loadPaper() {
  try { S.paper = await api("/api/paper"); } catch (e) { S.paper = { error: e.message }; }
  if (S.tab !== "paper") return;
  const key = JSON.stringify(S.paper);
  if (key === S.paperKey && $("#view-paper").children.length) return;
  S.paperKey = key;
  renderPaper();
}
async function loadPaperTest() {
  try { S.paperTest = await api("/api/paper/test"); } catch (e) { S.paperTest = { error: e.message }; }
  if (S.tab === "paper") { S.paperKey = null; renderPaper(); }
  clearTimeout(ptTimer);
  const st = (S.paperTest && S.paperTest.status) || {};
  if (st.running && S.tab === "paper") ptTimer = setTimeout(loadPaperTest, 3000);
}
// ---------- 🧾 paper trade popups: taken, half booked, stop at break-even, closed ----------
// Each moment comes with /api/status (paper.events) under a key that never changes, so it pops up once in this
// browser, also after a reload. A page opened later doesn't replay the morning: the first time it looks, it only
// shows moments from the last 10 minutes.
function chime(kind) {
  if (!pref("alertSound") || !audioCtx) return;
  const notes = kind === "open" ? [660, 880, 1175] : kind === "win" ? [880, 1175] : kind === "loss" ? [523, 392] : [880, 880];
  try {
    if (audioCtx.state === "suspended") audioCtx.resume();
    notes.forEach((f, i) => {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain(), t = audioCtx.currentTime + i * 0.18;
      o.frequency.value = f; o.connect(g); g.connect(audioCtx.destination);
      g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.3, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.3);
      o.start(t); o.stop(t + 0.32);
    });
  } catch (_) { /* audio blocked */ }
}
function paperSeenLoad(day) {
  try { const v = JSON.parse(localStorage.getItem("paperSeen") || "{}"); return new Set(v.day === day ? v.keys || [] : []); } catch (_) { return new Set(); }
}
function paperSeenSave(day, keys) { try { localStorage.setItem("paperSeen", JSON.stringify({ day, keys: [...keys] })); } catch (_) { /* storage full */ } }
function checkPaper(p) {
  if (!p || !S.status) return;
  const day = String(S.status.now || "").slice(0, 10), now = new Date(S.status.now).getTime();
  const first = !S.paperSeen || S.paperSeen.day !== day;
  if (first) S.paperSeen = { day, keys: paperSeenLoad(day) };
  const fresh = (p.events || []).filter((e) => !S.paperSeen.keys.has(e.key));
  if (!fresh.length) return;
  fresh.forEach((e) => S.paperSeen.keys.add(e.key));
  paperSeenSave(day, S.paperSeen.keys);
  const show = first ? fresh.filter((e) => now - new Date(e.time).getTime() < 10 * 60000) : fresh;
  show.forEach((e) => announceTrade(e, false, false));
  if (show.length) chime(show.some((e) => e.type === "open") ? "open" : chimeKind(show.find((e) => e.type === "close") || show[0]));   // one sound for all
  if (S.tab === "paper") { S.paperKey = null; loadPaper(); }
}
const chimeKind = (e) => (e.type === "open" ? "open" : e.type === "close" ? (e.net > 0.5 ? "win" : e.net < -0.5 ? "loss" : "info") : "info");
const reasonText = (r) => {
  r = String(r || "");
  if (r === "target") return "target hit";
  if (/^₹[\d,]+ profit$/.test(r)) return r + " reached";
  if (r.startsWith("closed at")) return "closed when the app restarted";
  if (/^(stop-loss|break-even stop|trailing stop)/.test(r)) return r.replace(" (gap)", "") + " hit" + (r.includes("(gap)") ? " (price jumped past it)" : "");
  return r;
};
// Where a trade is sold for profit: the target, or the price that makes it ₹X up after costs (exact, on the tick).
const sellAt = (p) => p.sell_at ?? p.target;
const sellByRupees = (p) => !!p.sell_why && p.sell_why !== "target";
const sellLabel = (p) => (sellByRupees(p) ? `Sell at ${esc(p.sell_why)}` : "Target");
const protectHTML = (p) => (p.protect_at != null ? `🔒 At ₹${fmt(p.protect_at)} (${esc(p.protect_words)}): ${p.books_half ? "sell half and " : ""}move the stop-loss to break-even` : "");
function tradeText(e) {
  const lots = (n) => `${fmt0(n)} lot${n === 1 ? "" : "s"}`;
  if (e.type === "open") return { title: `🧾 Paper trade taken: ${e.underlying}`,
    body: `${e.action} ${e.option} · buy near ₹${fmt(e.entry)} · stop-loss ₹${fmt(e.stop)} · ${sellByRupees(e) ? `sell at ₹${fmt(e.sell_at)} (${e.sell_why})` : `target ₹${fmt(e.target)}`} · ${lots(e.lots)}` };
  if (e.type === "booked") return { title: `🔒 Half booked: ${e.underlying}`,
    body: `Sold ${fmt0(e.lots_sold)} of ${lots(e.lots)} of ${e.option} at ₹${fmt(e.price)}. Stop-loss for the other ${lots(e.lots_left)} is now ₹${fmt(e.stop)}.` };
  if (e.type === "breakeven") return { title: `🔒 Stop-loss to break-even: ${e.underlying}`, body: `${e.option}: stop-loss is now ₹${fmt(e.stop)}.` };
  const icon = e.net > 0.5 ? "✅" : e.net < -0.5 ? "❌" : "➖";
  return { title: `${icon} ${cap(reasonText(e.reason))}: ${e.underlying}`, body: `Sold ${e.option} at ₹${fmt(e.price)} · paper result ${signedRupee(e.net)}` };
}
function announceTrade(e, sample = false, sound = true) {
  tradePopup(e, sample);
  if (sound) chime(chimeKind(e));
  const t = tradeText(e);
  desktopNotify((sample ? "SAMPLE · " : "") + t.title, t.body, "paper", e.type === "open");
  if (document.hidden && !sample) { S.paperUnseen = (S.paperUnseen || 0) + 1; updateTitle(); }
}
const TPOP_MAX = 6;
function tradePopup(e, sample = false) {
  const box = $("#trade-pops");
  if (!box) return;
  const ce = String(e.action).includes("CE"), opt = esc(e.option), lots = (n) => `${fmt0(n)} lot${n === 1 ? "" : "s"}`;
  const t = tradeText(e);
  let cls = "info", body = "";
  if (e.type === "open") {
    cls = "open";
    body = `<div class="tpop-opt"><span class="chip ${ce ? "g" : "r"}">${esc(e.action)}</span><b class="num">${opt}</b><button class="btn tiny" data-copy="${opt}" title="Copy the option's name">⧉</button></div>
      <div class="small muted">${esc(e.level_name)} alert${e.expiry ? ` · expiry ${esc(e.expiry)}` : ""}</div>
      <div class="levels"><div class="lv e"><div class="k">Buy near</div><div class="v num">₹${fmt(e.entry)}</div></div>
        <div class="lv s"><div class="k">Stop-loss</div><div class="v num">₹${fmt(e.stop)}</div></div>
        <div class="lv t"><div class="k">${sellLabel(e)}</div><div class="v num">₹${fmt(sellAt(e))}</div></div></div>
      ${e.protect_at != null ? `<div class="small" style="margin-bottom:3px">${protectHTML(e)}.</div>` : ""}
      <div class="small">Paper size: ${lots(e.lots)} × ${fmt0(e.lot_size)} = ${fmt0(e.qty)} qty · ${rupee(e.premium)}</div>
      <div class="small muted">1 lot costs about ${rupee(e.lot_cost)} and loses about ${rupee(e.lot_loss)} at the stop-loss.</div>`;
  } else if (e.type === "booked") {
    const lvl = (String(e.why || "").match(/ at (₹[\d,]+ profit|\+[\d.]+R)$/) || [])[1];
    body = `<div class="small">Sold ${fmt0(e.lots_sold)} of ${lots(e.lots)} of <b class="num">${opt}</b> at ₹${fmt(e.price)}${lvl ? `, the ${esc(lvl)} level` : ""} (${pct(e.chg_pct)} from the buy price).</div>
      <div class="small" style="margin-top:3px">Stop-loss for the other ${lots(e.lots_left)} moved to <b>₹${fmt(e.stop)}</b>, about the buy price plus charges.</div>`;
  } else if (e.type === "breakeven") {
    body = `<div class="small"><b class="num">${opt}</b>: stop-loss moved to <b>₹${fmt(e.stop)}</b>, about the buy price plus charges.</div>`;
  } else {
    cls = e.net > 0.5 ? "win" : e.net < -0.5 ? "loss" : "info";
    body = `<div class="small">Sold <b class="num">${opt}</b> at ₹${fmt(e.price)} · bought at ₹${fmt(e.entry)} (${pct(e.chg_pct)})</div>
      <div style="margin-top:4px">Paper result <b class="${pnlCls(e.net)}">${signedRupee(e.net)}</b> <span class="muted small">${rText(e.r)}</span></div>`;
  }
  const k = paperKeyOf({ id: e.trade_id, opened_at: e.opened_at, option: e.option });
  const el = document.createElement("div");
  el.className = `tpop ${cls} ${ce ? "ce" : "pe"}`;
  el.innerHTML = `<div class="tpop-head"><b>${esc(t.title)}</b><span class="grow"></span><span class="muted small tpop-time">${timeIST(e.time)} IST</span>
      <button class="tpop-x" data-tpop-close title="Close">✕</button></div>${body}
    <div class="row" style="margin-top:8px">${e.trade_id != null ? `<button class="btn small" data-tpop-open="${esc(k)}">Open the trade</button>` : ""}<span class="grow"></span>
      ${sample ? `<span class="chip a">Sample</span>` : ""}<span class="muted small">Practice trade · no order sent</span></div>`;
  box.insertBefore(el, box.querySelector(".tpop"));
  const all = $$(".tpop", box);
  all.slice(TPOP_MAX).forEach((x) => x.remove());
  popClearAll();
}
function popClearAll() {
  const box = $("#trade-pops"), n = $$(".tpop", box).length;
  let b = $(".tpop-clear", box);
  if (n < 2) { if (b) b.remove(); return; }
  if (!b) { b = document.createElement("button"); b.className = "btn small tpop-clear"; b.dataset.tpopClear = "1"; box.prepend(b); }
  b.textContent = `Close all ${n}`;
}
async function openPaperTrade(k) {
  (S.paperOpen || (S.paperOpen = new Set())).add(k);
  if (S.tab !== "paper") switchTab("paper");
  S.paperKey = null; await loadPaper();
  const row = $$("[data-ptoggle]").find((x) => x.dataset.ptoggle === k);
  if (row) row.scrollIntoView({ behavior: "smooth", block: "center" });
}
function sampleTrade() {
  const p = ((S.paper && S.paper.history && S.paper.history.trades_list) || [])[0], at = (S.status && S.status.now) || new Date().toISOString();
  if (!p) return { type: "open", key: "sample", trade_id: null, time: at, opened_at: at, underlying: "NIFTY", action: "BUY CE", option: "NIFTY (sample)", level_name: "Fast move",
    expiry: null, lots: 2, lot_size: 65, qty: 130, entry: 100, stop: 90, target: 120, premium: 13065, lot_cost: 6500, lot_loss: 700,
    sell_at: 120, sell_why: "target", protect_at: 110, protect_words: "+1R", books_half: true };
  return { type: "open", key: "sample", trade_id: p.id, time: p.opened_at, opened_at: p.opened_at, underlying: p.underlying, action: p.action, option: p.option,
    level_name: p.level_name, expiry: p.expiry ? String(p.expiry).slice(0, 10) : null, lots: p.lots, lot_size: p.lot_size, qty: p.qty, entry: p.entry,
    stop: p.stop0, target: p.target, premium: p.premium, lot_cost: p.lot_cost, lot_loss: p.lot_loss,
    sell_at: p.sell_at, sell_why: p.sell_why, protect_at: p.protect_at, protect_words: p.protect_words, books_half: p.books_half };
}
function popupControlsHTML() {
  const canNotify = CAN_NOTIFY, deskOn = canNotify && Notification.permission === "granted" && pref("alertDesktop");
  return `<div class="panel pop-controls" style="margin-bottom:16px"><div class="panel-title"><h3>🔔 Trade popups</h3></div>
    <div class="small muted">When a paper trade is taken, half booked, moved to break-even or closed, a popup appears on whichever tab you're on and stays until you close it, with a sound${canNotify ? " and a desktop notification that shows even when this window is in the background" : ""}.
      After opening the dashboard, ${TOUCH ? "tap" : "click"} anywhere on it once so the browser allows the sound.</div>
    <div class="row" style="margin-top:10px">
      <button class="btn small" data-psound title="Play a sound for new alerts and paper trades">${pref("alertSound") ? "🔊 Sound on" : "🔇 Sound off"}</button>
      ${canNotify ? `<button class="btn small" data-pdesk title="Show a desktop notification for new alerts and paper trades, even when this window is in the background">${deskOn ? "🖥 Desktop alerts on" : "🖥 Desktop alerts off: turn on"}</button>` : ""}
      <button class="btn small" data-psample>Show a sample popup</button></div></div>`;
}

function paperPosHTML(p) {
  const ce = String(p.action).includes("CE");
  const stopChip = p.stop_kind === "stop-loss" ? `<span class="chip r">Stop-loss ₹${fmt(p.stop)}</span>`
    : `<span class="chip g" title="${p.stop_kind === "break-even stop" ? "Moved to entry plus charges: the rest of this trade can't lose unless the price jumps past it" : "Following the best price " + fmt(p.trail_r, 1) + "R behind"}">${p.stop_kind === "break-even stop" ? "🔒 Break-even stop" : "📈 Trailing stop"} ₹${fmt(p.stop)}</span>`;
  return `<div class="alert" data-sym="${esc(p.underlying)}">
    <div class="row"><span class="chip ${ce ? "g" : "r"}">${esc(p.action)}</span><span class="chip">${esc(p.level_name)}</span><span class="chip b">PAPER</span>
      <span class="muted small">since ${timeIST(p.opened_at)} IST</span>${p.stale === "price" ? `<span class="chip a" title="No new option price for over a minute: the stop-loss and target are checked again when prices come back">price not updating</span>`
        : p.stale === "unclosed" ? `<span class="chip a" title="The collector wasn't running at the exit time. It sells this paper trade at its last seen price when it starts.">not closed: collector was off at exit time</span>` : ""}<span class="grow"></span>
      <b class="${pnlCls(p.net)}" style="font-size:18px">${rupee(p.net)}</b><span class="muted small">${rText(p.r)}</span></div>
    <div class="big" style="margin:8px 0 4px">${esc(p.option)}</div>
    <div class="levels"><div class="lv e"><div class="k">Bought at</div><div class="v num">₹${fmt(p.entry)}</div></div>
      <div class="lv"><div class="k">Now</div><div class="v num">₹${fmt(p.last_price)}</div></div>
      <div class="lv t"><div class="k">${sellLabel(p)}</div><div class="v num">₹${fmt(sellAt(p))}</div></div></div>
    <div class="chips">${stopChip}${!p.be_done && p.protect_at != null ? `<span class="chip" title="An exact price, worked out with the same slippage and charges as the result">${protectHTML(p)}</span>` : ""}<span class="chip">${fmt0(p.lots)} lot${p.lots === 1 ? "" : "s"} × ${fmt0(p.lot_size)} = ${fmt0(p.qty)} qty${p.qty_open !== p.qty ? ` · ${fmt0(p.qty_open)} still open` : ""}</span>
      <span class="chip" title="Quantity × the price with slippage">Paid ${rupee(p.premium)}</span>${p.expiry ? `<span class="chip">Expiry ${esc(String(p.expiry).slice(0, 10))}</span>` : ""}
      <span class="chip ${p.worst_case < 0 ? "r" : "g"}" title="If the stop is hit now (gaps aside), after slippage and charges">If stopped now: ${rupee(p.worst_case)}</span></div>
    ${(p.legs || []).length ? `<div class="small muted">${p.legs.map((l) => `${timeIST(l.time)} sold ${fmt0(l.qty)} at ₹${fmt(l.price)} (${esc(l.why)})`).join(" · ")}</div>` : ""}
    <div class="small" style="color:#c9d1e6">${esc(p.note)}</div>
    <button class="btn tiny" style="margin-top:8px" data-ptoggle="${esc(paperKeyOf(p))}">${(S.paperOpen || new Set()).has(paperKeyOf(p)) ? "▾ Hide details" : "▸ Every detail"}</button>
    ${(S.paperOpen || new Set()).has(paperKeyOf(p)) ? paperTradeDetail(p) : ""}</div>`;
}

const paperKeyOf = (p) => `${p.id ?? ""}|${p.opened_at}|${p.option}`;
function paperTradeDetail(p) {
  const ce = String(p.action).includes("CE"), open = p.status === "open";
  const kv = (k, v, cls = "") => `<div class="ptkv"><div class="k">${k}</div><div class="v ${cls}">${v}</div></div>`;
  const legs = (p.legs || []).map((l) => `<tr><td>${esc(String(l.time).slice(0, 10))} ${timeIST(l.time)}</td><td class="n">${fmt0(l.qty)}</td><td class="n">₹${fmt(l.price)}</td><td class="n">${rupee(l.qty * l.price)}</td><td class="small">${esc(l.why)}</td></tr>`).join("");
  const moves = (p.stop_moves || []).map((m) => `<li>${timeIST(m.time)}: stop moved to ₹${fmt(m.stop)} (${esc(m.why)})</li>`).join("");
  return `<div class="pt-detail">
    <div class="ptkvs">
      ${kv("Option", `<b class="${ce ? "up" : "down"}">${esc(p.action)}</b> <span class="num">${esc(p.option)}</span> <button class="btn tiny" data-copy="${esc(p.option)}" title="Copy the option's name">⧉</button>`)}
      ${kv("Expiry", esc(p.expiry ? String(p.expiry).slice(0, 10) : "–"))}
      ${kv("Alert", `${esc(p.level_name)} on <b>${esc(p.underlying)}</b> · ${esc(String(p.opened_at).slice(0, 10))} ${timeIST(p.opened_at)} IST`)}
      ${kv("Size", `<b>${fmt0(p.lots)} lot${p.lots === 1 ? "" : "s"}</b> × ${fmt0(p.lot_size)} = <b>${fmt0(p.qty)}</b> qty`)}
      ${kv("Bought at", `₹${fmt(p.entry)} <span class="muted small">alert price · ₹${fmt(p.fill)} with slippage</span>`)}
      ${kv("Money paid", `<b>${rupee(p.premium)}</b> <span class="muted small">${fmt0(p.qty)} × ₹${fmt(p.fill)}</span>`)}
      ${kv("Stop-loss", `₹${fmt(p.stop0)} <span class="muted small">${p.stop_pct != null ? fmt(p.stop_pct, 1) + "% below" : ""}${p.stop > p.stop0 + 1e-9 ? ` · now ₹${fmt(p.stop)} (${esc(p.stop_kind)})` : ""}</span>`, "down")}
      ${kv("Target", `₹${fmt(p.target)}${sellByRupees(p) ? ` <span class="muted small">· sells at ₹${fmt(p.sell_at)} (${esc(p.sell_why)}) if that comes first</span>` : ""}`, "up")}
      ${kv("Break-even step", p.protect_at != null ? `₹${fmt(p.protect_at)} <span class="muted small">at ${esc(p.protect_words)}: ${p.books_half ? "sells half, " : ""}stop-loss to ₹${fmt(p.be_price)}</span>` : "off")}
      ${kv("Planned loss at the stop", rupee(-p.risk_rupees), "down")}
      ${kv("Break-even price", `₹${fmt(p.be_price)} <span class="muted small">gets the money paid and charges back</span>`)}
      ${open ? kv("Now", `₹${fmt(p.last_price)} <span class="muted small">at ${timeIST(p.last_time)}</span>`) :
        kv("Sold at", `${p.exit_avg != null ? "₹" + fmt(p.exit_avg) + (p.legs.length > 1 ? " average" : "") : "–"} <span class="muted small">${p.closed_at ? "at " + timeIST(p.closed_at) : ""}</span>`)}
      ${kv("How it ended", open ? "still open" : esc(p.reason), open ? "muted" : p.net >= 0 ? "up" : "down")}
    </div>
    ${legs ? `<table class="mini"><thead><tr><th>Sold</th><th>Qty</th><th>Price</th><th>Value</th><th>Why</th></tr></thead><tbody>${legs}</tbody></table>` : ""}
    ${moves ? `<ul class="why">${moves}</ul>` : ""}
    <div class="money small"><span>Price change ${rupee(p.gross)}</span><span>Slippage ${rupee(-p.slippage)}</span><span>Charges ${rupee(-p.charges)} <span class="muted">(${fmt0(p.orders)} orders: brokerage, STT, exchange, SEBI, stamp, GST)</span></span>
      <b class="${pnlCls(p.net)}">= ${rupee(p.net)}${open ? " if sold now" : ""} (${rText(p.r)})</b></div>
    ${p.note ? `<div class="small muted">Why this size: ${esc(p.note)}</div>` : ""}</div>`;
}

function paperTradesTable(list, max = 400) {
  if (!list || !list.length) return `<div class="muted small" style="padding:10px">None yet.</div>`;
  const openSet = S.paperOpen || (S.paperOpen = new Set());
  return `<div class="table-wrap" style="max-height:560px"><table class="rows pt-table"><thead><tr><th></th><th>Date</th><th>Time</th><th>Symbol</th><th>Option</th><th>Expiry</th><th title="Lots × lot size = quantity">Lots × size</th><th>Paid</th><th>Entry</th><th>Stop</th><th>Target</th><th>Sold at</th><th>How it ended</th><th>₹ net</th><th>R</th></tr></thead><tbody>
    ${list.slice(0, max).map((p) => { const k = paperKeyOf(p), on = openSet.has(k); return `<tr class="pt-row" data-ptoggle="${esc(k)}" title="Click for every detail of this trade"><td class="muted pc-x">${on ? "▾" : "▸"}</td><td class="pc-day">${esc(p.day)}</td><td class="pc-time">${timeIST(p.opened_at)}</td><td class="pc-sym"><b data-sym="${esc(p.underlying)}" data-sym-link="1" class="link" title="Open the chart">${esc(p.underlying)}</b><div class="muted small">${esc(p.level_name)}</div></td>
      <td class="small pc-opt ${String(p.action).includes("CE") ? "up" : "down"}">${esc(p.action)}<div class="num" style="color:#c9d1e6">${esc(p.option)}</div></td><td class="small pc-x">${esc(p.expiry ? String(p.expiry).slice(0, 10) : "–")}</td>
      <td class="n pc-x">${fmt0(p.lots)} × ${fmt0(p.lot_size)}<div class="muted small">${fmt0(p.qty)} qty</div></td><td class="n pc-x">${rupee(p.premium)}</td><td class="n pc-x">${fmt(p.entry)}</td><td class="n pc-x">${fmt(p.stop0)}</td><td class="n pc-x">${fmt(p.target)}</td>
      <td class="n pc-x">${p.status === "open" ? `<span class="muted">now ${fmt(p.last_price)}</span>` : p.exit_avg != null ? fmt(p.exit_avg) + `<div class="muted small">${timeIST(p.closed_at)}</div>` : "–"}</td>
      <td class="small pc-end ${p.status === "open" ? "muted" : p.net >= 0 ? "up" : "down"}">${p.status === "open" ? "open" : esc(p.reason)}${(p.legs || []).length > 1 ? " · half booked" : ""}</td>
      <td class="n pc-net ${pnlCls(p.net)}">${rupee(p.net)}</td><td class="n pc-r ${pnlCls(p.r)}">${rText(p.r)}</td></tr>${on ? `<tr class="pt-open"><td colspan="15">${paperTradeDetail(p)}</td></tr>` : ""}`; }).join("")}</tbody></table></div>`;
}
function togglePaperTrade(k) {
  const s = S.paperOpen || (S.paperOpen = new Set());
  s.has(k) ? s.delete(k) : s.add(k);
  S.paperKey = null; renderPaper();
}
function skippedTable(list, max = 300) {
  if (!list || !list.length) return `<div class="muted small" style="padding:10px">None.</div>`;
  return `<div class="table-wrap" style="max-height:360px"><table class="rows sk-table"><thead><tr><th>Date</th><th>Time</th><th>Symbol</th><th>Alert</th><th>Why it was skipped</th></tr></thead><tbody>
    ${list.slice(0, max).map((s) => `<tr data-sym="${esc(s.underlying)}"><td>${esc(s.day)}</td><td>${timeIST(s.time)}</td><td><b>${esc(s.underlying)}</b></td><td class="small">${esc(s.action)} ${esc(s.option || "")} · ${esc(LEVEL_NAME[s.kind] || s.kind)}</td>
      <td class="small" style="white-space:normal;min-width:300px">${esc(s.reason)}</td></tr>`).join("")}</tbody></table></div>`;
}
function paperTiles(x) {
  return `<div class="stats" style="margin:10px 0">
    <div class="stat"><div class="k">Trades</div><div class="v">${fmt0(x.trades)}</div></div>
    <div class="stat" title="Trades that made money after slippage and charges"><div class="k">Won / lost</div><div class="v"><span class="up">${fmt0(x.wins)}</span> / <span class="down">${fmt0(x.losses)}</span></div></div>
    <div class="stat"><div class="k">Win rate</div><div class="v">${fmt0(x.win_rate)}%</div></div>
    <div class="stat" title="After slippage and charges"><div class="k">Net result</div><div class="v ${pnlCls(x.net)}">${rupee(x.net)}</div></div>
    <div class="stat" title="Average per trade in multiples of its planned risk"><div class="k">Average</div><div class="v ${pnlCls(x.avg_r)}">${rText(x.avg_r)}</div></div>
    <div class="stat" title="Total won ÷ total lost; above 1 makes money"><div class="k">Profit factor</div><div class="v ${x.profit_factor >= 1 ? "up" : x.profit_factor != null ? "down" : ""}">${x.profit_factor != null ? fmt(x.profit_factor) : "–"}</div></div>
    <div class="stat"><div class="k">Biggest loss</div><div class="v ${pnlCls(x.largest_loss)}">${rupee(x.largest_loss)}</div></div>
    <div class="stat"><div class="k">Worst day</div><div class="v ${pnlCls(x.worst_day)}">${rupee(x.worst_day)}</div></div>
    <div class="stat" title="Largest fall from a high point of the running total"><div class="k">Worst drawdown</div><div class="v ${x.max_drawdown > 0.5 ? "down" : ""}">${rupee(-x.max_drawdown)}</div></div>
    <div class="stat"><div class="k">Losing days</div><div class="v">${fmt0(x.losing_days)} of ${fmt0(x.days)}</div></div></div>`;
}
function smallTable(title, head, rows) {
  if (!rows.length) return "";
  return `<div class="panel"><div class="panel-title"><h3>${title}</h3></div><div class="table-wrap"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div></div>`;
}
function drawPaperEquity(id, eq) {
  const el = $("#" + id);
  if (!el || !eq || eq.length < 2) return;
  const ch = LightweightCharts.createChart(el, {
    autoSize: true, handleScroll: { vertTouchDrag: false }, layout: { background: { color: "#0d1426" }, textColor: "#8b96b3", fontSize: 11 },
    grid: { vertLines: { color: "#161f36" }, horzLines: { color: "#161f36" } }, rightPriceScale: { borderColor: "#22304f" },
    timeScale: { borderColor: "#22304f", timeVisible: true, secondsVisible: false }, crosshair: { mode: 0 }, localization: { priceFormatter: (p) => rupee(p) },
  });
  let last = 0;
  const pts = eq.map((e) => { let t = Math.floor(new Date(e.time).getTime() / 1000) + 19800; if (t <= last) t = last + 1; last = t; return { time: t, value: e.value }; });
  const up = pts[pts.length - 1].value >= 0;
  const ser = ch.addAreaSeries({ lineColor: up ? "#22c55e" : "#f05252", topColor: up ? "rgba(34,197,94,.25)" : "rgba(240,82,82,.25)", bottomColor: "rgba(0,0,0,0)", lineWidth: 2, priceLineVisible: false });
  ser.setData(pts);
  ser.createPriceLine({ price: 0, color: "#4a5578", lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  ch.timeScale().fitContent();
  paperCharts.push(ch);
}

function lotFitHTML(T) {
  const f = T.lot_fit;
  if (!f || !f.alerts) return "";
  const few = f.fit_both < f.alerts * 0.2;
  return `<div class="small ${few ? "" : "muted"}" style="margin:-4px 0 12px">${few ? "⚠️ " : ""}1 lot fits your limits on <b>${fmt0(f.fit_both)}</b> of ${fmt0(f.alerts)} past alerts
    (stop-loss within ${rupee(T.risk_per_trade)}: ${fmt0(f.fit_risk)} · price within your ${rupee(T.capital)} capital: ${fmt0(f.fit_cash)}). A typical lot cost ${rupee(f.median_lot_cost)} and would lose ${rupee(f.median_lot_loss)} at its stop-loss.</div>`;
}
function changesText(list) {
  return (list || []).map((c) => `<b>${esc(c.label)}</b> ${esc(c.old)} → ${esc(c.new)}`).join(" · ");
}
function heldText(r) {
  return `⏳ The market is open, so these changes wait until it closes and start with the next session: ${changesText(r.held)}.`
    + ((r.applied || []).length ? ` Applied now, because they lower risk: ${changesText(r.applied)}.` : "");
}
function pendingHTML(p) {
  if (!p || !(p.changes || []).length) return "";
  return `<div class="panel" style="margin-bottom:12px;border-color:var(--amber)"><div class="small"><b>⏳ Rule changes waiting for the market to close</b>${p.saved_at ? ` (saved at ${esc(String(p.saved_at).slice(11, 16))})` : ""}: ${changesText(p.changes)}.</div>
    <div class="small muted" style="margin-top:4px">While the market is open, changes that add risk or trades wait, so the day keeps the rules it started with. They apply after 3:30 PM and start with the next session. Changes that lower risk apply at once.</div>
    <button class="btn tiny" style="margin-top:6px" data-pending-cancel>Cancel these changes</button></div>`;
}
async function cancelPending() {
  try {
    await api("/api/settings/pending/cancel", { method: "POST" });
    toast("Waiting rule changes cancelled. The current rules stay.", "ok");
    const lock = $("#settings-lock"); if (lock) lock.innerHTML = "";
    await pollStatus(); await loadPaper();
  } catch (err) { toast("Could not cancel: " + esc(err.message), "err"); }
}
function paperWarnings(list) {
  return (list || []).length ? `<div class="panel" style="margin-bottom:12px;border-color:var(--red)">${list.map((w) => `<div class="small" style="margin:3px 0">⚠️ ${esc(w)}</div>`).join("")}
    <button class="btn tiny" style="margin-top:6px" data-open="settings">⚙ Change capital and limits</button></div>` : "";
}
function whatIfHTML(T) {
  const W = T.what_ifs || [];
  if (W.length < 2) return "";
  const held = (w) => w.r_first > 0 && w.r_second > 0;
  const rows = W.map((w, i) => `<tr${i === 0 ? ' style="background:#121b31"' : ""}><td style="white-space:normal"><b>${esc(w.name)}</b></td><td class="n">${fmt0(w.trades)}</td>
    <td class="n ${pnlCls(w.sum_r)}">${w.sum_r > 0 ? "+" : ""}${fmt(w.sum_r, 1)}R</td><td class="n ${pnlCls(w.r_first)}">${w.r_first > 0 ? "+" : ""}${fmt(w.r_first, 1)}R <span class="muted small">(${fmt0(w.n_first)})</span></td>
    <td class="n ${pnlCls(w.r_second)}">${w.r_second > 0 ? "+" : ""}${fmt(w.r_second, 1)}R <span class="muted small">(${fmt0(w.n_second)})</span></td><td class="n ${pnlCls(w.net)}">${rupee(w.net)}</td>
    <td class="n ${pnlCls(w.largest_loss)}">${rupee(w.largest_loss)}</td><td class="n ${w.max_drawdown > 0 ? "down" : ""}">${rupee(-w.max_drawdown)}</td><td>${i === 0 ? "" : held(w) ? `<span class="chip g">both halves</span>` : w.trades ? `<span class="chip">not both</span>` : ""}</td></tr>`);
  return `<div class="panel" style="margin-top:12px"><div class="panel-title"><h3>What if you changed one rule?</h3><span class="muted small">same past alerts · R = multiples of the planned loss</span></div>
    <div class="table-wrap"><table><thead><tr><th></th><th>Trades</th><th>Total</th><th>First half</th><th>Second half</th><th>Net ₹</th><th>Biggest loss</th><th>Worst drawdown</th><th></th></tr></thead><tbody>${rows.join("")}</tbody></table></div>
    <div class="small muted" style="margin-top:6px">The period is split at ${esc(T.split_day || "")}. A change that helps in only one half is probably luck. A filter also changes which later alerts get taken (trades a day, one open at a time), so results can jump around between similar settings. Any rule picked because it looks best here will look better here than it does live, so try it on paper for a few weeks first.
      Costs over X% of the planned loss means: skip alerts whose stop-loss is so close that slippage and charges eat a big part of it.</div></div>`;
}

function paperTestHTML() {
  const T = S.paperTest;
  if (!T) return `<div class="skeleton"></div>`;
  if (T.error) return `<div class="panel empty">Could not load the paper test: ${esc(T.error)}</div>`;
  const st = T.status || {};
  const runBtn = `<button class="btn primary" id="pt-run" ${st.running ? "disabled" : ""}>${st.running ? "Testing…" : T.state === "done" ? "↻ Run the alert test again" : "▶ Run the alert test"}</button>`;
  const head = `<div class="panel-title"><h3>🧪 Your paper rules on past alerts</h3><div class="row">${runBtn}</div></div>`;
  const prog = st.running ? `<div class="small">${esc(st.message || "Starting…")}</div><div class="progress"><i style="width:${st.total ? (100 * (st.done || 0)) / st.total : 3}%"></i></div>` :
    (st.state === "failed" || st.state === "stopped") ? `<div class="chip r" style="white-space:normal;margin:6px 0">⚠️ ${esc(st.message)}</div>` : "";
  const how = `<div class="small muted" style="margin-top:8px">How it works: it takes the alerts from the ⚡ live alert test (every past alert, priced with the real option's past 5-minute prices from Groww)
    and replays them day by day in the order they fired, with exactly the rules above: the same skips, sizes, daily limit and stop moves the live paper trader uses.
    A level is judged only on alerts from <b>earlier</b> days (no peeking at the future). Where a 5-minute candle can't tell the order, it assumes the worse case: a stop touched in the same candle as the target counts first.
    Slippage and charges are taken off every trade. Past results don't guarantee future ones, and no rules can promise zero losses.</div>`;
  if (T.state === "no_alert_test") return `<div class="panel" style="margin-top:16px">${head}${prog}<div class="small">This needs the ⚡ live alert test first: it downloads past 5-minute candles and option prices from Groww (about 10–20 minutes, in the background), then these rules are replayed on them in a second.</div>${how}</div>`;
  if (T.state === "no_paths") return `<div class="panel" style="margin-top:16px">${head}${prog}<div class="small">Your last alert test was run before paper trading existed, so it didn't keep each option's prices after the alert. Run it again (about 10–20 minutes) and these results fill in.</div>${how}</div>`;
  const m = T.meta || {}, x = T.main || {}, V = T.variants || [], over = x.over_limit || [];
  const verdict = !x.trades ? `<div class="panel warn">No alert passed the rules in this period (${fmt0(x.skipped)} skipped, reasons below). With your risk per trade of ${rupee(T.risk_per_trade)}, check whether 1 lot fits: that is the most common reason.</div>` :
    `<div class="panel ${x.net > 0 ? "" : "warn"}" style="margin-bottom:12px">${x.net > 0 ? "✅" : "⚠️"} Over ${fmt0(T.days)} past trading days these rules took <b>${fmt0(x.trades)}</b> of ${fmt0(T.alerts)} alerts:
      <b class="up">${fmt0(x.wins)} won</b> and <b class="down">${fmt0(x.losses)} lost</b>, <b class="${pnlCls(x.net)}">${rupee(x.net)}</b> in total after costs.
      The biggest single loss was ${rupee(x.largest_loss)} and the worst day ${rupee(x.worst_day)} (your limits: ${rupee(T.risk_per_trade)} a trade, ${rupee(T.daily_max_loss)} a day).
      ${x.net > 0 ? "" : over.length ? " <b>These rules did not make money on these days.</b> Keep it on paper." : " <b>The rules kept the losses small, but they did not make money on these days.</b> Keep it on paper."} ${x.days_limit_hit ? `The kill switch stopped trading on ${fmt0(x.days_limit_hit)} day${x.days_limit_hit === 1 ? "" : "s"}.` : ""}
      ${over.length ? `<div class="chip r" style="white-space:normal;margin-top:8px;display:block">⚠️ ${fmt0(over.length)} trade${over.length === 1 ? "" : "s"} lost more than your ${rupee(T.risk_per_trade)} limit (worst ${rupee(over[0].net)}: ${esc(over[0].underlying)} ${esc(over[0].action)}, ${fmt0(over[0].lots)} lots).
        ${over.some((p) => String(p.reason).includes("(gap)")) ? "The option's price jumped past the stop-loss between two 5-minute candles, so it sold below the stop. A stop-loss can't stop a jump: the gap allowance and the lots cap in the rules keep that within your limit." : ""}</div>` : ""}</div>`;
  const vrows = V.map((v) => `<tr><td style="white-space:normal"><b>${esc(v.name)}</b></td><td class="n">${fmt0(v.trades)}</td><td class="n">${fmt0(v.win_rate)}%</td><td class="n ${pnlCls(v.net)}">${rupee(v.net)}</td>
    <td class="n ${pnlCls(v.avg_r)}">${rText(v.avg_r)}</td><td class="n">${v.profit_factor != null ? fmt(v.profit_factor) : "–"}</td><td class="n ${pnlCls(v.largest_loss)}">${rupee(v.largest_loss)}</td><td class="n ${pnlCls(v.worst_day)}">${rupee(v.worst_day)}</td><td class="n down">${rupee(-v.max_drawdown)}</td><td class="n">${fmt0(v.losing_days)} of ${fmt0(v.days)}</td></tr>`);
  const comp = smallTable("Compared with", ["", "Trades", "Win rate", "Net ₹", "Avg", "Profit factor", "Biggest loss", "Worst day", "Worst drawdown", "Losing days"], vrows);
  const skips = smallTable("Why alerts were skipped", ["Reason", "Alerts"], (x.skip_reasons || []).map((r) => `<tr><td>${esc(r.label)}</td><td class="n">${fmt0(r.alerts)}</td></tr>`));
  const exits = smallTable("How trades ended", ["Exit", "Trades", "₹ net"], (x.by_exit || []).map((r) => `<tr><td>${esc(r.exit)}</td><td class="n">${fmt0(r.trades)}</td><td class="n ${pnlCls(r.net)}">${rupee(r.net)}</td></tr>`));
  const levels = smallTable("By level", ["Level", "Trades", "Win rate", "Avg", "₹ net"], (x.by_level || []).map((r) => `<tr><td>${esc(r.name)}</td><td class="n">${fmt0(r.trades)}</td><td class="n">${fmt0(r.win_rate)}%</td><td class="n ${pnlCls(r.avg_r)}">${rText(r.avg_r)}</td><td class="n ${pnlCls(r.net)}">${rupee(r.net)}</td></tr>`));
  const byDay = smallTable("By day", ["Day", "Trades", "Won", "Lost", "₹ net"], (x.by_day || []).map((d) => `<tr><td>${esc(d.day)}</td><td class="n">${fmt0(d.trades)}</td><td class="n up">${fmt0(d.wins)}</td><td class="n down">${fmt0(d.losses)}</td><td class="n ${pnlCls(d.net)}">${rupee(d.net)}</td></tr>`));
  return `<div class="panel" style="margin-top:16px">${head}${prog}
    <div class="small muted">Alerts ${esc(m.from)} to ${esc(m.to)} (${fmt0(T.days)} days with priced alerts) on ${fmt0((m.symbols || []).length)} symbols · alert test ran ${esc(String(m.ran_at || "").slice(0, 16).replace("T", " "))} IST.</div>
    ${paperWarnings(T.warnings)}${paperTiles(x)}${verdict}${lotFitHTML(T)}
    ${(x.equity || []).length > 1 ? `<div class="panel" style="margin-bottom:12px"><div class="panel-title"><h3>Running total of the paper trades</h3><span class="muted small">₹ after costs</span></div><div id="pt-chart" style="height:220px"></div></div>` : ""}
    ${comp}${whatIfHTML(T)}<div class="grid2" style="margin-top:12px">${skips}${exits}${levels}${byDay}</div>
    <div class="panel"><div class="panel-title"><h3>Every paper trade on past alerts</h3><span class="muted small">newest first · losing trades included</span></div>${paperTradesTable(x.trades_list, 600)}</div>
    <details style="margin-top:10px"><summary class="small muted" style="cursor:pointer">Skipped alerts and why (${fmt0(x.skipped)})</summary>${skippedTable(x.skipped_list, 600)}</details>
    ${how}</div>`;
}

function paperRulesForm(P) {
  const s = P.settings || {}, L = P.limits || {}, lv = new Set(s.levels || []);
  return `<details class="panel" style="margin-top:16px" ${S.paperEdit ? "open" : ""} id="pr-box"><summary style="cursor:pointer"><b>⚙ Change the paper rules</b> <span class="muted small">risk per trade and daily loss limit are in Settings</span></summary>
    <form id="pr-form" style="margin-top:12px">
      <div class="row" style="align-items:flex-start;gap:26px">
        <div><div class="small muted" style="margin-bottom:4px">Alerts to take</div>${PLEVELS.map(([k, n]) => { const t = (P.track || {})[k]; return `<label class="row small" style="gap:6px;margin:3px 0"><input type="checkbox" name="lv_${k}" ${lv.has(k) ? "checked" : ""}> ${esc(n)}${k === "MOVE" ? ` <span class="muted">(riskier)</span>` : ""}${t ? ` <span class="${t.avg_r > 0 ? "up" : "down"}" title="Average result per alert after costs in the alert test, counting only alerts cheap enough to take (${fmt0(t.n)} alerts)">${rText(t.avg_r)}</span>${t.skipped ? ` <span class="muted">· skipped by the track record</span>` : ""}` : ""}</label>`; }).join("")}
          <label class="row small" style="gap:6px;margin:8px 0 0"><input type="checkbox" name="paper_use_track_record" ${s.use_track_record ? "checked" : ""}> Skip levels that lost money in the alert test</label></div>
        <div class="small"><label class="row" style="justify-content:space-between">Trades a day <input type="number" name="max_trades_per_day" min="1" max="50" value="${esc(L.max_trades)}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between">Open at a time <input type="number" name="max_open_positions" min="1" max="20" value="${esc(L.max_open)}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between">Stop after losses in a row <input type="number" name="paper_stop_after_losses" min="0" max="20" value="${esc(s.stop_after_losses)}" style="width:70px"></label>
          <label class="row" style="gap:6px" title="One trade per stock a day, but a stock can be traded again once its trade that day has closed in profit"><input type="checkbox" name="paper_again_after_win" ${s.again_after_win ? "checked" : ""}> Trade a stock again after a win</label>
          <label class="row" style="justify-content:space-between">No new trades after <input type="text" name="paper_last_entry" value="${esc(s.last_entry)}" style="width:70px" pattern="\\d{1,2}:\\d{2}"></label></div>
        <div class="small"><label class="row" style="justify-content:space-between">Break-even at +R (0 = off) <input type="number" name="paper_breakeven_at_r" min="0" max="10" step="0.25" value="${esc(s.breakeven_at_r)}" style="width:70px"></label>
          <label class="row" style="gap:6px"><input type="checkbox" name="paper_book_half" ${s.book_half ? "checked" : ""}> Book half there (2+ lots)</label>
          <label class="row" style="justify-content:space-between">Trail the stop R behind (0 = off) <input type="number" name="paper_trail_r" min="0" max="10" step="0.25" value="${esc(s.trail_r)}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between">Target at +R <input type="number" name="paper_target_r" min="0.5" max="10" step="0.25" value="${esc(s.target_r)}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between" title="Once a trade is this many rupees up after slippage and charges: book half (with 2+ lots, if ticked) and move the stop to break-even. When set, it replaces Break-even at +R.">Break-even at ₹ profit (0 = off) <input type="number" name="paper_protect_rupees" min="0" step="50" value="${esc(s.protect_rupees ?? 0)}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between" title="Sell everything once the whole trade is this many rupees up after slippage and charges, or at the target if that comes first.">Sell all at ₹ profit (0 = off) <input type="number" name="paper_profit_rupees" min="0" step="50" value="${esc(s.profit_rupees ?? 0)}" style="width:70px"></label></div>
        <div class="small"><label class="row" style="justify-content:space-between" title="Skips alerts whose stop-loss is so close that slippage and charges would eat more than this share of the planned loss">Skip if costs are over (% of planned loss) <input type="number" name="paper_max_cost_pct" min="1" max="500" step="1" value="${esc(Math.round((s.max_cost_r ?? 0.5) * 100))}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between">Lots a trade at most (0 = no cap) <input type="number" name="paper_max_lots" min="0" max="500" value="${esc(s.max_lots ?? 10)}" style="width:70px"></label>
          <label class="row" style="justify-content:space-between" title="Each trade is sized so the loss stays within your risk per trade even if the price jumps this many R past the stop-loss before it sells">Allow for a jump past the stop (R) <input type="number" name="paper_gap_allowance_r" min="0" max="5" step="0.05" value="${esc(s.gap_allowance_r ?? 0.25)}" style="width:70px"></label></div>
      </div>
      <div class="row" style="margin-top:12px"><label class="row small" style="gap:6px"><input type="checkbox" name="paper_enabled" ${P.enabled ? "checked" : ""}> Paper trading on</label><span class="grow"></span>
        <button class="btn" type="button" data-open="settings">⚙ Risk per trade and daily limit</button><button class="btn primary" type="submit">Save rules</button></div>
      <div class="small muted" style="margin-top:6px">Saving restarts the collector (a few seconds). Open paper trades are kept. While the market is open, changes that add risk or trades wait until it closes; changes that lower risk apply at once.</div>
    </form></details>`;
}

function renderPaper() {
  const el = $("#view-paper"), P = S.paper;
  if (!el) return;
  paperCharts.forEach((c) => { try { c.remove(); } catch (_) { /* gone */ } }); paperCharts = [];
  if (!P) { el.innerHTML = `<div class="skeleton"></div>`; return; }
  if (P.error) { el.innerHTML = `<div class="panel empty">Could not load paper trading: ${esc(P.error)}</div>`; return; }
  const D = P.day || {}, H = P.history || {}, L = P.limits || {}, c = (S.status && S.status.collector) || {};
  const used = Math.max(0, -Math.min(0, D.worst_case || 0)), usedPct = L.daily_max_loss ? Math.min(100, (100 * used) / L.daily_max_loss) : 0;
  const state = !P.enabled ? `<span class="chip">Off</span>` : D.stopped ? `<span class="chip r" style="white-space:normal">⛔ ${esc(D.stopped)}</span>`
    : !c.running ? `<span class="chip a">Collector not running: start it to paper trade</span>` : `<span class="chip g">Active: waiting for alerts</span>`;
  const banner = `<div class="panel warn" style="margin-bottom:16px"><b>🧾 Paper trading: practice only.</b> These trades are simulated on live option prices. <b>No order is ever sent to Groww</b> and nothing here touches your money.
    No rules can promise zero losses. These rules cap what one trade (<b>${rupee(L.risk_per_trade)}</b>) and one day (<b>${rupee(L.daily_max_loss)}</b>) can lose, and every losing trade is shown below.</div>`;
  const today = `<div class="panel" style="margin-bottom:16px"><div class="panel-title"><h3>${D.is_today ? "Today" : "Last session"} · ${esc(D.day || "")}</h3>${state}</div>
    <div class="stats">
      <div class="stat" title="Closed trades plus open ones at their last price, after slippage and charges"><div class="k">Paper P&amp;L</div><div class="v ${pnlCls((D.realised || 0) + (D.open_pnl || 0))}">${rupee((D.realised || 0) + (D.open_pnl || 0))}</div></div>
      <div class="stat"><div class="k">Trades</div><div class="v">${fmt0(D.trades)} of ${fmt0(L.max_trades)}</div></div>
      <div class="stat" title="Closed losses plus open trades counted at their stop-loss"><div class="k">Daily loss limit used</div><div class="v">${rupee(used)} <span class="muted small">of ${rupee(L.daily_max_loss)}</span></div>
        <div class="bar" style="margin-top:6px"><i style="width:${usedPct}%;background:${usedPct >= 80 ? "var(--red)" : usedPct >= 50 ? "var(--amber)" : "var(--green)"}"></i></div></div>
      <div class="stat"><div class="k">Risk per trade</div><div class="v">${rupee(L.risk_per_trade)}</div></div></div>
    <div style="margin-top:12px">${(D.open || []).length ? D.open.map(paperPosHTML).join("") : `<div class="muted small">No open paper trade.${P.enabled ? " When an alert passes the rules, it is bought here at the alert's price and managed on live prices." : ""}</div>`}</div>
    ${(D.closed || []).length ? `<h4 style="margin:14px 0 6px">Closed</h4>${paperTradesTable(D.closed)}` : ""}
    ${(D.skipped || []).length ? `<h4 style="margin:14px 0 6px">Alerts skipped (${fmt0(D.skipped.length)})</h4>${skippedTable(D.skipped)}` : ""}</div>`;
  const hist = !H.trades && !(H.trades_list || []).length ? `<div class="panel empty" style="margin-bottom:16px"><div class="big">🧾</div>No paper trades yet. They start with the next live alert that passes the rules (market hours, with the collector running).</div>` :
    `<div class="panel" style="margin-bottom:16px"><div class="panel-title"><h3>All paper trades so far</h3><span class="muted small">after slippage and charges</span></div>
      ${paperTiles(H)}${(H.equity || []).length > 1 ? `<div id="pa-chart" style="height:200px;margin-bottom:12px"></div>` : ""}
      <div class="grid2">${smallTable("By day", ["Day", "Trades", "Won", "Lost", "₹ net"], (H.by_day || []).map((d) => `<tr><td>${esc(d.day)}</td><td class="n">${fmt0(d.trades)}</td><td class="n up">${fmt0(d.wins)}</td><td class="n down">${fmt0(d.losses)}</td><td class="n ${pnlCls(d.net)}">${rupee(d.net)}</td></tr>`))}
        ${smallTable("Why alerts were skipped", ["Reason", "Alerts"], (H.skip_reasons || []).map((r) => `<tr><td>${esc(r.label)}</td><td class="n">${fmt0(r.alerts)}</td></tr>`))}</div>
      ${paperTradesTable(H.trades_list)}</div>`;
  const rules = `<div class="panel"><div class="panel-title"><h3>The rules</h3><span class="muted small">same rules live and in the test below</span></div><ul class="why" style="font-size:13px">${(P.rules || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul></div>`;
  const keep = $$(".table-wrap", el).map((w) => [w.scrollTop, w.scrollLeft]);
  el.innerHTML = banner + pendingHTML(P.pending) + paperWarnings(P.warnings) + popupControlsHTML() + today + hist + rules + paperRulesForm(P) + paperTestHTML();
  $$(".table-wrap", el).forEach((w, i) => { if (keep[i]) [w.scrollTop, w.scrollLeft] = keep[i]; });
  drawPaperEquity("pa-chart", H.equity);
  drawPaperEquity("pt-chart", S.paperTest && S.paperTest.main && S.paperTest.main.equity);
  $("#pr-box").ontoggle = (e) => { S.paperEdit = e.target.open; };
  $("#pr-form").onsubmit = savePaperRules;
  const run = $("#pt-run");
  if (run) run.onclick = async () => {
    run.disabled = true;
    try {
      const set = (S.alertTest && S.alertTest.settings) || {};
      const r = await api("/api/alert-test/run", { method: "POST", body: JSON.stringify({ days: set.days || 60, stocks: set.stocks ?? 20 }) });
      toast(r.started ? "Running the alert test in the background (about 10–20 minutes). The paper results fill in when it's done." : esc(r.message));
    } catch (e) { toast("Could not start the test: " + esc(e.message), "err"); }
    loadPaperTest();
  };
}
async function savePaperRules(e) {
  e.preventDefault();
  const F = e.target, num = (n) => +F[n].value;
  const body = { paper_enabled: F.paper_enabled.checked, paper_levels: PLEVELS.map(([k]) => k).filter((k) => F["lv_" + k].checked),
    paper_use_track_record: F.paper_use_track_record.checked, max_trades_per_day: num("max_trades_per_day"), max_open_positions: num("max_open_positions"),
    paper_stop_after_losses: num("paper_stop_after_losses"), paper_last_entry: F.paper_last_entry.value, paper_breakeven_at_r: num("paper_breakeven_at_r"),
    paper_book_half: F.paper_book_half.checked, paper_trail_r: num("paper_trail_r"), paper_target_r: num("paper_target_r"),
    paper_again_after_win: F.paper_again_after_win.checked,
    paper_protect_rupees: num("paper_protect_rupees"), paper_profit_rupees: num("paper_profit_rupees"),
    paper_max_cost_r: num("paper_max_cost_pct") / 100, paper_max_lots: num("paper_max_lots"), paper_gap_allowance_r: num("paper_gap_allowance_r") };
  try {
    const r = await api("/api/paper/settings", { method: "POST", body: JSON.stringify(body) });
    if ((r.held || []).length) toast(heldText(r), "ok", 10000);
    else toast(`✅ Paper rules saved${r.restarted ? "; collector restarted" : ""}.`, "ok");
    S.paperEdit = false; S.paperKey = null;
    await loadPaper(); loadPaperTest();
  } catch (err) { toast("Could not save: " + esc(err.message), "err"); }
}

// ---------- settings, glossary, collector ----------
const SWITCHES = ["include_etfs", "include_sme", "include_bse_indices", "commodities"];
function openSettings() {
  const s = (S.status && S.status.settings) || {}, F = $("#settings-form");
  F.capital.value = s.capital; F.risk_per_trade_pct.value = s.risk_per_trade_pct; F.daily_max_loss_pct.value = s.daily_max_loss_pct;
  const pend = S.status && S.status.pending, lock = $("#settings-lock");
  if (lock) lock.innerHTML = pend && (pend.changes || []).length ? `⏳ Waiting for the market to close: ${changesText(pend.changes)}. <a href="#" data-pending-cancel>Cancel these changes</a>` : "";
  SWITCHES.forEach((k) => (F[k].checked = !!s[k]));
  const calc = () => {
    const rt = +F.risk_per_trade_pct.value, dl = +F.daily_max_loss_pct.value;
    const warn = dl < rt ? "⚠️ The daily stop is smaller than one trade's risk, so most trades can't be taken. Make it 2–3 times the risk per trade."
      : rt > 2 ? `⚠️ ${fmt(rt, 1)}% a trade is a lot: 5 losses in a row would lose about ${fmt0(100 * (1 - (1 - rt / 100) ** 5))}% of your capital. Most traders risk 1–2%.` : "";
    $("#settings-calc").innerHTML = `= <b>${rupee((F.capital.value * rt) / 100)}</b> risk per trade · <b>${rupee((F.capital.value * dl) / 100)}</b> daily stop${warn ? `<div class="small" style="color:var(--amber);margin-top:4px">${warn}</div>` : ""}`;
  };
  F.oninput = calc; calc();
  $("#dlg-settings").showModal();
}
async function saveSettings(e) {
  const F = $("#settings-form");
  if (e.submitter && e.submitter.value === "cancel") return;
  e.preventDefault();
  try {
    const body = { capital: +F.capital.value, risk_per_trade_pct: +F.risk_per_trade_pct.value, daily_max_loss_pct: +F.daily_max_loss_pct.value };
    SWITCHES.forEach((k) => (body[k] = F[k].checked));
    const r = await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
    $("#dlg-settings").close();
    if ((r.held || []).length) toast(heldText(r), "ok", 10000);
    else toast(`✅ Saved: ${rupee(r.settings.capital)} capital, ${rupee(r.settings.risk_per_trade)} risk per trade. Quantities updated${r.restarted ? "; collector restarted" : ""}.`, "ok");
    await pollStatus();
    if (r.needs_rebuild) {
      const st = (S.status && S.status.plan) || {};
      if (!st.running) { await api("/api/plan/build", { method: "POST" }); toast("Rebuilding the plan to add what you switched on. It updates by itself when done."); await pollStatus(); }
      else toast("A plan build is running; build again when it finishes to include what you switched on.");
    }
    loadPlan(true);
  } catch (err) { toast("Could not save: " + esc(err.message), "err"); }
}
async function openGlossary() {
  if (!S.glossary) S.glossary = await api("/api/glossary");
  $("#glossary-body").innerHTML = Object.entries(S.glossary.glossary).map(([k, v]) => `<div><b>${esc(k)}</b><br><span class="muted">${esc(v)}</span></div>`).join("") +
    Object.entries(S.glossary.grades).map(([g, [n, d]]) => `<div>${gradeBadge(g)}<br><span class="muted">${esc(d)}</span></div>`).join("");
  $("#dlg-glossary").showModal();
}
async function copyText(text, done = "Copied " + text) {
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(text);
    else {                                  // browsers offer navigator.clipboard only on localhost and https
      const t = document.createElement("textarea");
      t.value = text; t.readOnly = true; t.style.cssText = "position:fixed;top:0;left:0;opacity:0;font-size:16px";
      ($("dialog[open]") || document.body).appendChild(t); t.select(); t.setSelectionRange(0, text.length);
      const ok = document.execCommand("copy"); t.remove();
      if (!ok) throw new Error("copy refused");
    }
    toast(esc(done));
  } catch (_) { toast("Could not copy. Press and hold the text to copy it.", "err"); }
}
async function collectorAction(action) {
  try { await api("/api/collector/" + action, { method: "POST" }); toast(`Collector ${action === "stop" ? "stopped" : "started"}.`, "ok"); setTimeout(pollStatus, 800); }
  catch (e) { toast(esc(e.message), "err"); }
}

// ---------- 📱 phone access (webapp/phone.py; only on the computer the app runs on) ----------
let phoneTimer = null;
async function openPhone() {
  S.phoneWhere = "wifi"; S.phoneIds = null;
  $("#phone-body").innerHTML = `<div class="skeleton"></div>`;
  $("#dlg-phone").showModal();
  try {
    let P = await api("/api/phone");
    if (P.running && !P.code && !P.devices.length) P = await api("/api/phone/code", { method: "POST" });
    renderPhone(P);
  } catch (e) { $("#phone-body").innerHTML = `<div class="panel empty">${esc(e.message)}</div>`; }
  clearInterval(phoneTimer);
  phoneTimer = setInterval(async () => {                    // shows a phone the moment it connects
    if (!$("#dlg-phone").open) { clearInterval(phoneTimer); return; }
    try { renderPhone(await api("/api/phone")); } catch (_) { /* next time */ }
  }, 2000);
}
function renderPhone(P) {
  const ids = P.devices.map((d) => d.id), fresh = S.phoneIds && P.devices.find((d) => !S.phoneIds.includes(d.id));
  S.phoneIds = ids;
  if (fresh) toast(`✅ <b>${esc(fresh.name)} connected.</b>`, "ok");
  const act = async (path, body) => { try { renderPhone(await api(path, { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) })); } catch (e) { toast(esc(e.message), "err"); } };
  const el = $("#phone-body");
  let html;
  if (!P.on || !P.running) {
    html = `<p>See your alerts, live prices, paper trades and tomorrow's plan on your phone. AlgoTrade keeps running on this computer; the phone shows it.</p>
      <ul class="why"><li>Only phones you connect with a code can open it.</li><li>Nothing is put on the internet. The phone needs the same Wi-Fi, or Tailscale when you're away from home.</li>
      <li>This computer must stay awake with AlgoTrade running.</li></ul>
      ${P.error ? `<div class="chip r" style="white-space:normal;margin:8px 0">⚠️ ${esc(P.error)}</div>` : ""}
      <button class="btn primary" id="ph-on" style="margin:10px 0">Turn on phone access</button>`;
  } else {
    const link = P.links.find((l) => l.where === S.phoneWhere), left = P.code ? Math.max(1, Math.ceil(P.code.seconds_left / 60)) : 0;
    const devices = P.devices.map((d) => `<div class="phone-row"><span>📱 <b>${esc(d.name)}</b> <span class="muted small">last used ${ago(d.seen * 1000)}</span></span><span class="grow"></span>
        <button class="btn small" data-ph-remove="${esc(d.id)}">Remove</button></div>`).join("");
    const noTail = S.phoneWhere === "away" && !P.tailscale;
    const steps = noTail ? `<p>To open AlgoTrade away from home, use <b>Tailscale</b>, a free app that joins your phone and this computer in a private network.</p>
        <ol class="phone-steps"><li>Install it on this computer and on your phone: <a href="https://tailscale.com/download" target="_blank" rel="noopener">tailscale.com/download</a></li>
        <li>Sign in on both with the same account.</li><li>Come back here. A QR code for your phone appears in this tab. Its address works at home too.</li></ol>`
      : !link ? `<p>⚠️ This computer isn't on a Wi-Fi or home network right now. Connect it, and the QR code appears here.</p>`
      : !P.code ? `<p>To connect ${P.devices.length ? "another" : "a"} phone, make a new code. It works for 10 minutes.</p><button class="btn primary" id="ph-code">Connect ${P.devices.length ? "another" : "a"} phone</button>`
      : `<div class="phone-pair">${link.qr ? `<div class="qr">${link.qr}</div>` : `<div class="muted small">The QR code shows after the next restart with <code>./start.sh</code>. The address and code work now.</div>`}
        <ol class="phone-steps"><li>${S.phoneWhere === "wifi" ? "Put the phone on the <b>same Wi-Fi</b> as this computer." : "Switch Tailscale on, on the phone."}</li>
          <li>Scan the QR code with the phone's camera, or type this address in its browser:<br><span class="addr">${esc(link.url)}</span></li>
          <li>If it asks for a code: <div class="phone-code">${esc(P.code.code.slice(0, 4))} ${esc(P.code.code.slice(4))}</div><span class="muted small">works for ${left} more minute${left === 1 ? "" : "s"}</span></li>
          <li>Keep it as an app. iPhone: Share → <b>Add to Home Screen</b>. Android: ⋮ → <b>Add to Home screen</b>.</li></ol></div>
        <details class="small muted"><summary style="cursor:pointer">The phone can't open it?</summary><ul class="why"><li>If macOS asks whether Python may accept incoming connections, click <b>Allow</b>.</li>
          <li>Turn off VPN or iCloud Private Relay on the phone, and don't use a guest Wi-Fi: those often keep devices apart.</li>
          ${P.name_url && S.phoneWhere === "wifi" ? `<li>If the address changes one day, an iPhone can always use <span class="addr">${esc(P.name_url)}</span></li>` : ""}</ul></details>`;
    html = `<div class="seg" id="ph-where"><button data-w="wifi" class="${S.phoneWhere === "wifi" ? "on" : ""}">🏠 Same Wi-Fi</button><button data-w="away" class="${S.phoneWhere === "away" ? "on" : ""}">🌍 Away from home</button></div>
      <div style="margin:12px 0">${steps}</div>
      ${devices ? `<h4 style="margin:14px 0 4px">Connected phones</h4>${devices}` : ""}
      <div class="muted small" style="margin:12px 0">The phone works while this computer is awake. To stop it sleeping, start the app with <code>caffeinate -i ./start.sh</code>.</div>
      <button class="btn small" id="ph-off">Turn off phone access</button>`;
  }
  if (html === S.phoneHtml && el.firstElementChild && !el.querySelector(".skeleton")) return;      // unchanged: keep what is open
  S.phoneHtml = html; el.innerHTML = html;
  const on = $("#ph-on"), off = $("#ph-off"), code = $("#ph-code"), where = $("#ph-where");
  if (on) on.onclick = () => { on.disabled = true; act("/api/phone", { on: true }); };
  if (off) off.onclick = () => act("/api/phone", { on: false });
  if (code) code.onclick = () => act("/api/phone/code");
  if (where) where.onclick = (e) => { const b = e.target.closest("button"); if (b) { S.phoneWhere = b.dataset.w; renderPhone(P); } };
  $$("[data-ph-remove]", el).forEach((b) => (b.onclick = () => act("/api/phone/remove/" + b.dataset.phRemove)));
}

// ---------- wiring ----------
document.addEventListener("click", (e) => {
  const tc = e.target.closest("[data-tpop-close]"); if (tc) { tc.closest(".tpop").remove(); popClearAll(); return; }
  const tca = e.target.closest("[data-tpop-clear]"); if (tca) { $$("#trade-pops .tpop").forEach((x) => x.remove()); popClearAll(); return; }
  const to = e.target.closest("[data-tpop-open]"); if (to) { to.closest(".tpop").remove(); popClearAll(); openPaperTrade(to.dataset.tpopOpen); return; }
  if (e.target.closest("[data-psound]")) { toggleSound(); S.paperKey = null; renderPaper(); return; }
  if (e.target.closest("[data-pdesk]")) { toggleDesktop().then(() => { S.paperKey = null; renderPaper(); }); return; }
  if (e.target.closest("[data-psample]")) { announceTrade(sampleTrade(), true); return; }
  const cp = e.target.closest("[data-copy]");
  if (cp) { e.stopPropagation(); copyText(cp.dataset.copy); return; }
  const go = e.target.closest("[data-goto]");
  if (go) { e.preventDefault(); if (go.closest("#drawer")) { hideDrawer(); history.replaceState(null, ""); } switchTab(go.dataset.goto); return; }
  if (e.target.closest("#tab-more")) { $("#dlg-more").showModal(); return; }
  if (e.target.closest("[data-close-more]") || e.target.id === "dlg-more") { $("#dlg-more").close(); return; }
  const t = e.target.closest("[data-tab]"); if (t) { $("#dlg-more").close(); switchTab(t.dataset.tab); return; }
  const op = e.target.closest("[data-open]");
  if (op) { e.preventDefault(); $("#dlg-more").close(); ({ settings: openSettings, glossary: openGlossary, phone: openPhone })[op.dataset.open](); return; }
  const tip = TOUCH && e.target.closest(".stat[title], th[title], .oi-bars [title], .comp [title]");     // no hover on a phone: tap shows the explanation
  if (tip) { toast(esc(tip.title), "", 6000); return; }
  const pc = e.target.closest("[data-pending-cancel]"); if (pc) { e.preventDefault(); cancelPending(); return; }
  const tg = e.target.closest("[data-ptoggle]");
  if (tg && !e.target.closest("[data-sym-link]")) { e.preventDefault(); togglePaperTrade(tg.dataset.ptoggle); return; }
  const card = e.target.closest("[data-sym]");
  if (card && !e.target.closest("#drawer-body .alert")) { openSymbol(card.dataset.sym); }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeDrawer();
  if (e.key === "Enter" && e.target.classList && e.target.classList.contains("card")) openSymbol(e.target.dataset.sym);
});
$("#drawer-close").onclick = closeDrawer;
$("#scrim").onclick = closeDrawer;
$("#settings-form").addEventListener("submit", saveSettings);
$("#pill-collector").onclick = () => {
  const running = S.status && S.status.collector && S.status.collector.running;
  if (!running) return collectorAction("start");
  if (confirm("Restart the background collector?")) collectorAction("restart");
};
if (!localStorage.getItem("introSeen")) $("#intro").classList.remove("hidden");
$("#intro-close").onclick = () => { localStorage.setItem("introSeen", "1"); $("#intro").classList.add("hidden"); };

(async function init() {
  if (history.state && history.state.drawer) history.replaceState(null, "");      // reloaded with the details open
  if (!ON_MAC) $$(".on-mac").forEach((b) => b.remove());
  await pollStatus();
  const want = location.hash.slice(1);
  switchTab(["live", "paper", "plan", "strategies", "commodities", "track", "logs", "health"].includes(want) ? want : S.status && S.status.market_open ? "live" : "plan");
  setInterval(pollStatus, 3000);
  setInterval(() => { if (!document.hidden && S.tab === "live") loadLive(); }, 2000);
  setInterval(() => { if (!document.hidden && S.tab === "logs") loadLogs(); }, 5000);
  setInterval(() => { if (!document.hidden && S.tab === "paper" && ((S.status && S.status.market_open) || (S.paper && S.paper.day && (S.paper.day.open || []).length))) loadPaper(); }, 3000);
})();
