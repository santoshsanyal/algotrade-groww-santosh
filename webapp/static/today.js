/* The Today screen: what to do now, open trades, profit or loss, latest alerts. Also the pieces it shares with the
   other screens: dates and times in plain words, alert cards and rows, trade cards, "more" sections.
   Loaded before app.js, whose helpers and state (S, api, esc, fmt ...) these functions use when they run.
   Display only: every rule and number comes from the server. */
"use strict";

// ---------- plain dates and times ----------
const hm12 = (hm) => {                                   // "15:10" -> "3:10 PM"
  const m = /^(\d{1,2}):(\d{2})/.exec(String(hm || ""));
  return m ? `${(+m[1] % 12) || 12}:${m[2]} ${+m[1] < 12 ? "AM" : "PM"}` : String(hm || "");
};
const niceDate = (iso) => (iso ? new Date(String(iso).slice(0, 10) + "T12:00:00+05:30")
  .toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "Asia/Kolkata" }).replace(",", "") : "");
const todayIST = () => String((S.status && S.status.now) || "").slice(0, 10);
const dayDiff = (iso) => Math.round((Date.parse(String(iso).slice(0, 10)) - Date.parse(todayIST())) / 864e5);
const dayWord = (iso) => (dayDiff(iso) === 0 ? "today" : dayDiff(iso) === 1 ? "tomorrow" : niceDate(iso));   // "today", "tomorrow", "Mon 4 Jan"

// ---------- small shared pieces ----------
const icon = (name) => `<svg class="ic"><use href="#i-${name}"/></svg>`;
// A section that stays folded until it is wanted. It remembers being open while the page refreshes itself.
function more(key, title, html, note = "") {
  if (!html) return "";
  return `<details class="more-box" data-more="${key}" ${S.more[key] ? "open" : ""}><summary>${title}${note ? ` <span class="muted">${note}</span>` : ""}</summary><div class="more-in">${html}</div></details>`;
}
const isCall = (action) => String(action).includes("CE");
const sideText = (action) => (isCall(action) ? "Buy call (CE)" : "Buy put (PE)");
const sideChip = (action) => `<span class="chip ${isCall(action) ? "g" : "r"}" title="${isCall(action) ? "A call gains when the price goes up" : "A put gains when the price goes down"}">${sideText(action)}</span>`;
const plural = (n, one, many) => `${fmt0(n)} ${Number(n) === 1 ? one : many || one + "s"}`;
const LEVEL_SHORT = { ORB: "Opening range", PDH: "Yesterday's high", PDL: "Yesterday's low", RANGE: "Tight 1-hour range", MOVE: "Fast move" };
const SKIP_SHORT = { late: "too late in the day", level: "this alert type is off", track: "this type lost money in tests", no_stop: "no valid stop-loss",
  daily_limit: "daily loss limit reached", streak: "stopped after losses in a row", max_trades: "no trades left today", max_open: "another trade was open",
  symbol: "already traded this stock", costs: "charges too high", lot_risk: "1 lot risks too much", room: "daily limit nearly used", cash: "1 lot costs too much",
  asleep: "the computer had just woken" };
// A trade open while the computer slept: nothing watched its stop-loss or target meanwhile (both tabs use these).
const unwatchedText = (p) => (p && p.unwatched_min > 0 ? `not watched for ${Math.round(p.unwatched_min)} min while the computer slept` : "");
const unwatchedHTML = (p, lead = "") => (unwatchedText(p) ? `<span class="small" style="color:var(--amber)">${lead}${unwatchedText(p)}</span>` : "");

// ---------- alerts ----------
const alertKey = (a) => `${a.time}|${a.trading_symbol}|${a.kind || ""}`;
const alertIsNew = (a) => Date.now() - new Date(a.time).getTime() < 15 * 60000;
// What the paper trader did with an alert: { trade }, { skip } or null (paper trading off, or not decided yet).
function paperOn(a) {
  const D = S.paper && S.paper.day;
  if (!D || !String(a.time).startsWith(D.day)) return null;
  const same = (x, t) => x.option === a.trading_symbol && x.kind === a.kind && Math.abs(new Date(t) - new Date(a.time)) <= 10 * 60000;
  const trade = [...(D.open || []), ...(D.closed || [])].find((p) => same(p, p.opened_at));
  if (trade) return { trade };
  const skip = (D.skipped || []).find((s) => same(s, s.time));
  return skip ? { skip } : null;
}
function decisionChip(a) {
  const d = paperOn(a);
  if (!d) return "";
  if (d.trade) return `<span class="chip ${d.trade.net >= 0 ? "g" : "r"}" title="Taken as a paper trade${d.trade.status === "open" ? ", still open" : ""}">Paper ${signedRupee(d.trade.net)}${d.trade.status === "open" ? " · open" : ""}</span>`;
  return `<span class="chip" title="${esc(d.skip.reason)}">Skipped: ${esc(SKIP_SHORT[d.skip.code] || "by your rules")}</span>`;
}

function alertHTML(a) {
  const isNew = alertIsNew(a), d = paperOn(a), limit = ((S.status && S.status.settings) || {}).risk_per_trade;
  const over = isNum(limit) && a.risk_rupees > limit;
  const why = String(a.reason || "").split(" Note: 1 lot risks")[0].replace(/^Fast move: /, "");        // that note is the "over your limit" line below
  return `<div class="alert ${isNew && !(d && d.skip) ? "new" : ""}" data-sym="${esc(a.underlying)}">
    <div class="alert-head">${sideChip(a.action)}<b class="big">${esc(a.underlying)}</b>${isNew ? `<span class="chip g">New</span>` : ""}<span class="grow"></span>
      <span class="muted small">${timeIST(a.time)} · ${ago(a.time)}</span></div>
    <div class="opt-line"><span class="num">${esc(a.trading_symbol)}</span><button class="btn tiny" data-copy="${esc(a.trading_symbol)}" title="Copy the option's name, then search it in Groww">Copy name</button></div>
    <div class="levels"><div class="lv e"><div class="k">Buy near</div><div class="v num">₹${fmt(a.entry)}</div></div>
      <div class="lv s"><div class="k">Stop-loss</div><div class="v num">₹${fmt(a.stop_loss)}</div></div>
      <div class="lv t"><div class="k">Target</div><div class="v num">₹${fmt(a.target)}</div></div></div>
    <div class="fact-line"><span>${plural(a.lots, "lot")} of ${fmt0(a.lot_size)}</span><span>Costs about <b>${rupee(a.entry * a.lots * a.lot_size)}</b></span>
      <span class="${over ? "down" : ""}">Loses about <b>${rupee(a.risk_rupees)}</b> at the stop-loss${over ? `, over your ${rupee(limit)} limit` : ""}</span><span>Sell by ${hm12(a.exit_by)}</span></div>
    ${d ? `<div class="verdict ${d.trade ? "" : "skip"}">${d.trade ? `Taken as a paper trade: <b class="${pnlCls(d.trade.net)}">${signedRupee(d.trade.net)}</b>${d.trade.status === "open" ? ", still open" : `, ${esc(reasonText(d.trade.reason))}`}${unwatchedText(d.trade) ? " " + unwatchedHTML(d.trade, "· ") : ""}`
      : `<b>Your rules skip this one.</b> ${esc(d.skip.reason)}`}</div>` : ""}
    <div class="small muted">${a.kind ? `<b>${esc(LEVEL_SHORT[a.kind] || a.kind)}.</b> ` : ""}${esc(why)}</div></div>`;
}
function alertRow(a) {
  return `<button class="arow" data-alert="${esc(alertKey(a))}" title="Show the full alert"><span class="t muted">${timeIST(a.time)}</span>
    <span class="s"><b>${esc(a.underlying)}</b> <span class="${isCall(a.action) ? "up" : "down"}">${isCall(a.action) ? "Call" : "Put"}</span> <span class="muted small">${esc(LEVEL_SHORT[a.kind] || "")}</span></span>
    <span class="d">${decisionChip(a)}</span><span class="muted x">▸</span></button>`;
}
// A new alert your rules didn't skip is a full card; every other alert is one line until clicked
function alertList(list, max = 100) {
  const open = S.alertOpen, rows = [];
  let run = [];
  const flush = () => { if (run.length) rows.push(`<div class="rowbox">${run.join("")}</div>`); run = []; };
  list.slice(0, max).forEach((a) => {
    if (alertIsNew(a) && !(paperOn(a) || {}).skip) { flush(); rows.push(alertHTML(a)); }
    else if (open.has(alertKey(a))) { flush(); rows.push(`<div class="opened"><button class="btn tiny fold" data-alert="${esc(alertKey(a))}">Close</button>${alertHTML(a)}</div>`); }
    else run.push(alertRow(a));
  });
  flush();
  return rows.join("");
}

// ---------- paper trades ----------
const paperKeyOf = (p) => `${p.id ?? ""}|${p.opened_at}|${p.option}`;
// Where the price is between the stop-loss and the target
function priceTrack(p) {
  const goal = sellAt(p), lo = Math.min(p.stop, p.entry, p.last_price), hi = Math.max(goal, p.last_price, p.entry), span = hi - lo || 1;
  const at = (v) => Math.max(0, Math.min(100, ((v - lo) / span) * 100)).toFixed(1);
  const a = Math.min(at(p.entry), at(p.last_price)), b = Math.max(at(p.entry), at(p.last_price)), up = p.last_price >= p.entry;
  return `<div class="ptrack" aria-hidden="true"><i class="fill ${up ? "g" : "r"}" style="left:${a}%;width:${(b - a).toFixed(1)}%"></i>
    <i class="mk s" style="left:${at(p.stop)}%"></i><i class="mk e" style="left:${at(p.entry)}%"></i><i class="mk t" style="left:${at(goal)}%"></i><i class="now" style="left:${at(p.last_price)}%"></i></div>`;
}
function stopWord(p) { return p.stop_kind === "break-even stop" ? "Stop (break-even)" : p.stop_kind === "trailing stop" ? "Stop (following)" : "Stop-loss"; }
function paperPosHTML(p) {
  const open = S.paperOpen.has(paperKeyOf(p)), safe = p.worst_case >= 0;
  const stale = p.stale === "price" ? `<span class="chip a" title="No new option price for over a minute. The stop-loss and target are checked again when prices come back.">price not updating</span>`
    : p.stale === "unclosed" ? `<span class="chip a" title="Live data was off at the exit time. This paper trade is sold at its last seen price when live data starts again.">not closed: live data was off</span>` : "";
  const slept = unwatchedText(p) ? `<span class="chip a" title="The computer slept while this trade was open, so nothing watched its stop-loss or target. Its result may differ from a watched trade.">${esc(unwatchedText(p))}</span>` : "";
  return `<div class="trade ${p.net >= 0 ? "win" : "loss"}">
    <div class="alert-head">${sideChip(p.action)}<b class="big link" data-sym="${esc(p.underlying)}" title="Open the chart">${esc(p.underlying)}</b>${stale}${slept}<span class="grow"></span>
      <b class="pnl ${pnlCls(p.net)}">${signedRupee(p.net)}</b></div>
    <div class="opt-line"><span class="num">${esc(p.option)}</span><span class="muted small">${plural(p.lots, "lot")} · since ${timeIST(p.opened_at)}${p.qty_open !== p.qty ? ` · ${fmt0(p.qty_open)} of ${fmt0(p.qty)} still held` : ""}</span></div>
    ${priceTrack(p)}
    <div class="levels four"><div class="lv s"><div class="k">${stopWord(p)}</div><div class="v num">₹${fmt(p.stop)}</div></div>
      <div class="lv e"><div class="k">Bought at</div><div class="v num">₹${fmt(p.entry)}</div></div>
      <div class="lv"><div class="k">Now</div><div class="v num">₹${fmt(p.last_price)}</div></div>
      <div class="lv t"><div class="k">${sellLabel(p)}</div><div class="v num">₹${fmt(sellAt(p))}</div></div></div>
    <div class="fact-line"><span>If the stop is hit now: <b class="${safe ? "up" : "down"}">${signedRupee(p.worst_case)}</b></span>${!p.be_done && p.protect_at != null ? `<span>${protectHTML(p)}</span>` : ""}
      <span class="grow"></span><button class="btn tiny" data-ptoggle="${esc(paperKeyOf(p))}">${open ? "Hide details" : "Details"}</button></div>
    ${open ? paperTradeDetail(p) : ""}</div>`;
}
function closedRow(p) {
  return `<button class="arow" data-opentrade="${esc(paperKeyOf(p))}" title="Open this trade"><span class="t muted">${timeIST(p.closed_at || p.opened_at)}</span>
    <span class="s"><b>${esc(p.underlying)}</b> <span class="${isCall(p.action) ? "up" : "down"}">${isCall(p.action) ? "Call" : "Put"}</span> <span class="muted small">${esc(cap(reasonText(p.reason)))}</span>${unwatchedText(p) ? " " + unwatchedHTML(p, "· ") : ""}</span>
    <span class="d"><b class="${pnlCls(p.net)}">${signedRupee(p.net)}</b></span><span class="muted x">▸</span></button>`;
}
function dayMoney(D) { return (D.realised || 0) + (D.open_pnl || 0); }
function limitUsed(D, L) {
  const used = Math.max(0, -Math.min(0, D.worst_case || 0)), share = L.daily_max_loss ? Math.min(100, (100 * used) / L.daily_max_loss) : 0;
  return { used, share, col: share >= 80 ? "var(--red)" : share >= 50 ? "var(--amber)" : "var(--green)" };
}
// The four numbers of the day, on Today and Paper trades
function dayTiles(P) {
  const D = P.day || {}, L = P.limits || {}, u = limitUsed(D, L), total = dayMoney(D);
  const won = (D.closed || []).filter((p) => p.net > 0.5).length, lost = (D.closed || []).filter((p) => p.net < -0.5).length;
  return `<div class="stats day">
    <div class="stat main"><div class="k">${D.is_today ? "Today's result" : `Result on ${esc(niceDate(D.day))}`} <span class="tag">paper</span></div><div class="v ${pnlCls(total)}">${signedRupee(total)}</div>
      <div class="sub">${(D.open || []).length ? `<span class="nb">Closed ${signedRupee(D.realised)}</span>, <span class="nb">open ${signedRupee(D.open_pnl)}</span>` : D.trades ? "After charges" : "No trades yet"}</div></div>
    <div class="stat"><div class="k">Open now</div><div class="v">${fmt0((D.open || []).length)}</div><div class="sub">${(D.open || []).length ? `Day's result if every stop is hit: <span class="nb">${signedRupee(D.worst_case)}</span>` : "Nothing at risk"}</div></div>
    <div class="stat"><div class="k">Trades taken</div><div class="v">${fmt0(D.trades)} <span class="of">of ${fmt0(L.max_trades)}</span></div><div class="sub">${won + lost ? `${fmt0(won)} won, ${fmt0(lost)} lost` : "None closed yet"}</div></div>
    <div class="stat"><div class="k">Daily loss limit used</div><div class="v">${rupee(u.used)} <span class="of">of ${rupee(L.daily_max_loss)}</span></div>
      <div class="bar"><i style="width:${u.share}%;background:${u.col}"></i></div></div></div>`;
}

// ---------- what to do now ----------
function planState() {
  const p = (S.status && S.status.plan) || {}, ss = (S.status && S.status.session) || {};
  return { ...p, fresh: !!p.plan_date && p.plan_date >= (ss.next || todayIST()) };
}
function nextStep() {
  const st = S.status || {}, ss = st.session || {}, c = st.collector || {}, now = String(st.now || "").slice(11, 16), L = S.live || {}, P = S.paper || {}, D = P.day || {};
  const start = `<button class="btn primary" data-live-on>Turn on live data</button>`, plan = planState();
  const planBtn = `<button class="btn primary" data-goto="plan">Open the plan</button>`;
  if (st.market_open) {
    if (!c.running) return { tone: "bad", title: "Live data is off", text: "The market is open, but no prices, alerts or paper trades come in until you turn it on.", act: start };
    if (!c.updated) return { tone: "busy", title: "Live data is starting", text: "Prices and alerts appear here in a minute or two." };
    if ((c.symbols_live ?? 0) === 0) return { tone: "bad", title: "No prices are coming in", text: "Live data is on, but Groww isn't sending prices. The health check says what to fix.", act: `<button class="btn primary" data-goto="health">Open the health check</button>` };
    const open = D.is_today ? D.open || [] : [];
    if (now >= ss.exit_by) return { tone: "warn", title: `It's past ${hm12(ss.exit_by)}: be out of every trade`, text: "Paper trades are sold at this time. If you still hold an option you bought in Groww for today, sell it before the close." };
    const fresh = L.is_today ? (L.signals || []).filter(alertIsNew) : [], go = fresh.find((a) => !(paperOn(a) || {}).skip);
    if (go) return { tone: "go", title: `New alert: ${sideText(go.action).toLowerCase().replace("(ce)", "(CE)").replace("(pe)", "(PE)")} on ${go.underlying}`,
      text: `Buy <b class="num">${esc(go.trading_symbol)}</b> only if it is still near <b>₹${fmt(go.entry)}</b>. Set the stop-loss at <b>₹${fmt(go.stop_loss)}</b> and the target at <b>₹${fmt(go.target)}</b>. If the price has run away, let it go.${go.risk_rupees > (st.settings || {}).risk_per_trade ? ` <span class="down">It can lose about ${rupee(go.risk_rupees)}, over your ${rupee(st.settings.risk_per_trade)} limit.</span>` : ""}`,
      act: `<button class="btn primary" data-copy="${esc(go.trading_symbol)}">Copy option name</button><button class="btn" data-goto="live">See the alert</button>`, sub: `${timeIST(go.time)}, ${ago(go.time)}` };
    const stop = D.is_today && D.stopped ? esc(D.stopped) : "";
    if (open.length) return { tone: "ok", title: open.length === 1 ? `One paper trade is open: ${open[0].underlying}` : `${open.length} paper trades are open`,
      text: `The app is watching ${open.length === 1 ? "it" : "them"} and sells at the stop-loss or the target by itself. Nothing for you to do.${stop ? ` ${stop}` : ""}` };
    if (now < ss.alerts_from) return { tone: "ok", title: `Wait until ${hm12(ss.alerts_from)}`, text: "The first minutes jump around. Don't buy yet. Alerts start then.", act: plan.fresh || plan.plan_date === todayIST() ? `<button class="btn" data-goto="plan">Look at today's plan</button>` : "" };
    if (stop) return { tone: "warn", title: "Your rules have stopped new trades for today", text: stop };
    if (now > ss.alerts_until) return { tone: "ok", title: "No more new alerts today", text: `Alerts stop at ${hm12(ss.alerts_until)}. The next plan is built after the market closes.` };
    if (fresh.length) return { tone: "ok", title: `Nothing to buy: your rules skip the ${fresh[0].underlying} alert`, text: `${esc(paperOn(fresh[0]).skip.reason)}` };
    return { tone: "ok", title: "Nothing to do right now", text: `The app is watching ${plural(c.symbols_live, "stock and index", "stocks and indices")}. When one breaks out, the option to buy, the stop-loss and the target show up here with a sound.` };
  }
  const opens = ss.next ? `The market opens ${dayWord(ss.next) === "today" || dayWord(ss.next) === "tomorrow" ? dayWord(ss.next) : `on ${dayWord(ss.next)}`} at ${hm12(ss.open)}.` : "";
  if (plan.running) return { tone: "busy", title: "Building the next plan", text: `${esc(plan.message || "")}<div class="progress"><i style="width:${plan.total ? (100 * (plan.done || 0)) / plan.total : 3}%"></i></div>` };
  if (plan.state === "failed" || plan.state === "stopped") return { tone: "bad", title: "The plan could not be built", text: esc(plan.message || ""), act: `<button class="btn primary" data-build>Build it again</button><button class="btn" data-goto="logs">See why</button>` };
  if (!c.running && ss.trading_day && now < ss.open) return { tone: "warn", title: `Turn on live data before ${hm12(ss.open)}`, text: "Without it there are no alerts, prices or paper trades today.", act: start + (plan.fresh ? `<button class="btn" data-goto="plan">Look at today's plan</button>` : "") };
  if (plan.fresh) return { tone: "ok", title: `The plan for ${dayWord(plan.plan_date)} is ready`, text: `Read the top ideas. ${dayWord(plan.plan_date) === "today" ? "Act" : "On the day, act"} only if a price crosses its entry after ${hm12(ss.alerts_from)}. ${opens}`,
    act: planBtn + (c.running ? "" : `<button class="btn" data-live-on>Turn on live data</button>`) };
  if (!c.running) return { tone: "warn", title: "Live data is off", text: `Turn it on so the next plan is built by itself and alerts work when the market opens. ${opens}`, act: start };
  return { tone: "ok", title: "Waiting for the next plan", text: `It is built by itself after 3:35 PM on trading days. ${opens}`, act: `<button class="btn" data-build>Build it now</button>` };
}
function timelineHTML() {
  const st = S.status || {}, ss = st.session || {}, now = String(st.now || "").slice(11, 16);
  if (!ss.trading_day) return "";
  const steps = [[ss.open, "Opens"], [ss.alerts_from, "Alerts start"], [ss.alerts_until, "Alerts end"], [ss.exit_by, "Sell all"], [ss.close, "Closes"], ["15:35", "Next plan"]];
  const at = steps.filter(([t]) => now >= t).length;             // how many are behind us
  return `<ol class="timeline">${steps.map(([t, l], i) => `<li class="${i < at - 1 ? "done" : i === at - 1 ? "on" : ""}"><b>${hm12(t).replace(/ [AP]M/, "")}</b><span>${l}</span></li>`).join("")}</ol>`;
}

// ---------- the blocks ----------
function todayNow() {
  const n = nextStep(), st = S.status || {};
  const kicker = st.market_open ? "What to do now" : "What's next";
  return `<div class="now ${n.tone}"><div class="now-main"><div class="kicker">${kicker}${n.sub ? ` · ${n.sub}` : ""}</div><h2>${n.title}</h2><div class="now-text">${n.text}</div>
      ${n.act ? `<div class="row now-act">${n.act}</div>` : ""}</div>${timelineHTML()}</div>`;
}
function todayIntro() {
  if (localStorage.getItem("introSeen")) return "";
  return `<div class="intro"><div><b>New here?</b><ol><li><b>Evening:</b> read the plan for the next day.</li><li><b>9:30 AM to 2:45 PM:</b> alerts say which option to buy, where to stop and where to sell.</li>
    <li><b>You</b> place the order in Groww. The app only practises with paper money.</li></ol></div><button class="btn small" data-intro-close>Got it</button></div>`;
}
function todayTrades() {
  const P = S.paper || {}, D = P.day || {}, open = D.open || [], closed = D.closed || [], n = 5;
  if (P.error) return `<div class="panel empty">Could not load the paper trades: ${esc(P.error)}</div>`;
  if (!P.enabled) return `<div class="block-head"><h3>Paper trades</h3></div><div class="panel empty small">Paper trading is off. <a href="#paper/rules" data-goto="paper/rules">Turn it on in the rules</a> to practise without money.</div>`;
  const warn = (P.warnings || []).length ? `<a class="notice" href="#paper/rules" data-goto="paper/rules">${plural(P.warnings.length, "thing")} to check in your paper rules</a>` : "";
  return `<div class="block-head"><h3>${D.is_today ? "Your paper trades" : `Paper trades on ${esc(niceDate(D.day))}`}</h3><a href="#paper" data-goto="paper">All paper trades</a></div>${warn}
    ${open.map(paperPosHTML).join("")}
    ${closed.length ? `<div class="rowbox">${closed.slice(0, n).map(closedRow).join("")}</div>` : ""}${closed.length > n ? `<button class="btn small" data-goto="paper">See all ${fmt0(closed.length)} closed trades</button>` : ""}
    ${!open.length && !closed.length ? `<div class="panel empty small">${S.status && S.status.market_open ? "No trade yet today. When an alert passes your rules, the app buys it here with practice money." : "No paper trades in this session."}</div>` : ""}`;
}
function todayAlerts() {
  const L = S.live || {}, list = L.signals || [], n = 6;
  const when = L.is_today === false ? `Alerts on ${esc(niceDate(L.session))}` : "Today's alerts";
  return `<div class="block-head"><h3>${when} <span class="count">${fmt0(list.length)}</span></h3><a href="#live" data-goto="live">Live market</a></div>
    ${list.length ? alertList(list, n) + (list.length > n ? `<button class="btn small" data-goto="live">See all ${fmt0(list.length)} alerts</button>` : "")
      : `<div class="panel empty small">${S.status && S.status.market_open ? "No alert yet." : "No alerts in the last session."}</div>`}`;
}
const priceRow = (p) => `<button class="arow px" data-sym="${esc(p.symbol)}"><span class="s"><b>${esc(p.symbol)}</b></span><span class="num">${fmt(p.ltp)}</span><b class="num ch ${p.change_pct >= 0 ? "up" : "down"}">${pct(p.change_pct, 2)}</b></button>`;
function todayMarket() {
  const L = S.live || {}, px = (L.prices || []).filter((p) => isNum(p.change_pct));
  if (!px.length) return "";
  const idx = px.filter((p) => p.is_index).slice(0, 5), mv = px.filter((p) => !p.is_index).sort((a, b) => Math.abs(b.change_pct) - Math.abs(a.change_pct)).slice(0, 5);
  return `<div class="block-head"><h3>${L.is_today === false ? `Market on ${esc(niceDate(L.session))}` : "Market"}</h3><a href="#live" data-goto="live">All prices</a></div>
    <div class="rowbox">${idx.map(priceRow).join("")}${mv.length ? `<div class="rowcap">Moving most</div>${mv.map(priceRow).join("")}` : ""}</div>`;
}
function todayPicks() {
  const P = S.plan;
  if (!P || !P.plan_date) return "";
  const old = P.plan_date < todayIST();
  const items = P.fno.map(fnoItem).filter((it) => !it.watch && (it.grade === "A" || it.grade === "B")).sort((a, b) => Math.abs(b.score) - Math.abs(a.score)).slice(0, 4);
  return `<div class="block-head"><h3>${old ? `Old plan, for ${esc(niceDate(P.plan_date))}` : `Top ideas for ${esc(dayWord(P.plan_date))}`}</h3><a href="#plan" data-goto="plan">Full plan</a></div>
    ${items.length ? `<div class="rowbox">${items.map((it) => `<button class="arow pick" data-sym="${esc(it.sym)}"><span class="s"><b>${esc(it.sym)}</b> ${gradeBadge(it.grade)}<span class="line">Buy a <b class="${it.bull ? "up" : "down"}">${it.bull ? "call (CE)" : "put (PE)"}</b> if it ${it.bull ? "goes above" : "falls below"} <b class="num">${fmt(it.entry)}</b></span></span><span class="muted x">▸</span></button>`).join("")}</div>`
      : `<div class="panel empty small">No strong option ideas in this plan.</div>`}`;
}

// ---------- loading and drawing ----------
async function loadToday() {
  const [L, P] = await Promise.all([api("/api/live").catch(() => null), api("/api/paper").catch((e) => ({ error: e.message }))]);
  if (L) S.live = L;
  S.paper = P;
  renderTop();
  if (S.tab === "today") renderToday();
  if (!S.plan && !S.planLoading) { S.planLoading = true; await loadPlan(); S.planLoading = false; if (S.tab === "today") renderToday(); }
}
function renderToday() {
  const el = $("#view-today");
  if (!S.paper || !S.status) { el.innerHTML = `<div class="skeleton"></div>`; return; }
  const market = S.status.market_open, ids = market ? [["trades", "alerts"], ["market", "picks"]] : [["picks", "alerts"], ["trades", "market"]];
  const order = market ? "open" : "closed";
  if (!$("#td-now") || S.todayOrder !== order) {                       // the frame; each block below is replaced only when it changed
    S.todayOrder = order; S.todayParts = {};
    el.innerHTML = `<div id="td-intro"></div><div id="td-now"></div><div id="td-stats"></div>
      <div class="today-grid"><div>${ids[0].map((k) => `<div class="block" id="td-${k}"></div>`).join("")}</div><div>${ids[1].map((k) => `<div class="block" id="td-${k}"></div>`).join("")}</div></div>`;
  }
  const parts = { intro: todayIntro(), now: todayNow(), stats: S.paper.error ? "" : dayTiles(S.paper), trades: todayTrades(), alerts: todayAlerts(), market: todayMarket(), picks: todayPicks() };
  Object.entries(parts).forEach(([k, html]) => { if (S.todayParts[k] !== html) { S.todayParts[k] = html; $("#td-" + k).innerHTML = html; } });
}
