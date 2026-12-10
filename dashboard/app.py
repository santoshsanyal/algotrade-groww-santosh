"""Dashboard. Run:  ./start.sh   (or: streamlit run dashboard/app.py)
Starting the dashboard also starts the live collector in the background."""
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from algotrade import backend, logview
from algotrade.config import ROOT, load_config
from algotrade.storage import Store
from algotrade.timeutil import is_market_open

cfg = load_config()
st.set_page_config(page_title="AlgoTrade", layout="wide")
st.title("AlgoTrade")
st.caption(f"Signals only. This tool never places orders. Capital ₹{cfg['capital']:,} · "
           f"risk per trade ₹{cfg['capital'] * cfg['risk']['risk_per_trade_pct'] / 100:,.0f}")


# ---- backend (collector) control -------------------------------------------
@st.cache_resource
def _autostart():
    return backend.start()


_autostart()
PREP_LOG = backend.DATA / "prep.log"
PREP_STATUS = backend.DATA / "prep_status.json"


def prep_status() -> dict:
    try:
        return json.loads(PREP_STATUS.read_text())
    except Exception:
        return {}
with st.sidebar:
    st.header("Backend")
    pid = backend.running_pid()
    st.write("🟢 Collector running" if pid else "🔴 Collector stopped")
    c1, c2 = st.columns(2)
    if c1.button("Start" if not pid else "Restart"):
        backend.stop()
        backend.start()
        st.rerun()
    if c2.button("Stop", disabled=not pid):
        backend.stop()
        st.rerun()
    auto = st.checkbox("Auto-refresh every 15 s", value=is_market_open(cfg))
    _last = logview.load({"Collector": backend.LOG}, max_lines=50)
    if not _last.empty:
        r0 = _last.iloc[0]
        icon = {"ERROR": "🔴", "WARNING": "🟠", "SIGNAL": "📣"}.get(r0["level"], "🔵")
        st.caption(f"Latest ({r0['time'][11:16]}): {icon} {r0['message'].splitlines()[0][:160]}")
    st.caption("Full details in the 📜 Logs tab.")

db = ROOT / cfg["storage"]["sqlite_path"]
store = Store(db)
market_open = is_market_open(cfg)
names = ["📈 Live market", "🗓️ Next-day plan"]
names = (names if market_open else names[::-1]) + ["📜 Logs"]
tabs = dict(zip(names, st.tabs(names)))


# ---- live tab ---------------------------------------------------------------
def render_live():
    latest = store.query(
        "SELECT * FROM chain_summary WHERE rowid IN (SELECT MAX(rowid) FROM chain_summary GROUP BY underlying)")
    if latest.empty:
        st.info("Waiting for the first option chain snapshot (market hours 09:15–15:30 IST). "
                "Check the collector log on the left.")
        return
    st.subheader("Breakout signals today")
    st.caption("Guidance only. Place trades yourself in Groww. Rows marked SKIP don't fit your capital or risk limit.")
    sig = store.query("SELECT * FROM signals WHERE substr(time,1,10)=date('now','+330 minutes') ORDER BY time DESC")
    if sig.empty:
        st.write("No breakout yet today.")
    else:
        take = sig[sig["status"] == "TAKE"]
        if not take.empty:
            top = take.iloc[0]
            st.success(f"**{top['action']} {top['trading_symbol']}** near ₹{top['entry']:.2f} · SL ₹{top['stop_loss']:.2f} · "
                       f"Target ₹{top['target']:.2f} · {top['lots']} lot(s) · exit by {top['exit_by']}  \n{top['reason']}")
        st.dataframe(sig.drop(columns=["reason"]), width="stretch", hide_index=True)

    st.subheader("F&O scanner (latest snapshot per underlying)")
    st.dataframe(latest.sort_values("underlying"), width="stretch", hide_index=True)
    syms = sorted(latest["underlying"])
    sym = st.selectbox("Underlying", syms, index=syms.index("NIFTY") if "NIFTY" in syms else 0)
    row = latest[latest["underlying"] == sym].iloc[0]
    for col, (k, label) in zip(st.columns(6), [("spot", "Spot"), ("atm", "ATM"), ("pcr", "PCR"), ("max_pain", "Max pain"),
                                               ("support", "Put OI wall"), ("resistance", "Call OI wall")]):
        v = row[k]
        col.metric(label, "-" if pd.isna(v) else f"{v:,.2f}")
    candles = store.query("SELECT * FROM candles_1m WHERE symbol=? ORDER BY start DESC LIMIT 375", (sym,)).iloc[::-1]
    if not candles.empty:
        fig = go.Figure(go.Candlestick(x=candles["start"], open=candles["open"], high=candles["high"],
                                       low=candles["low"], close=candles["close"], name=sym))
        fig.update_layout(height=380, margin=dict(l=10, r=10, t=30, b=10), xaxis_rangeslider_visible=False)
        st.plotly_chart(fig, width="stretch")
    chain = store.query("SELECT * FROM chain_rows WHERE underlying=? AND ts=(SELECT MAX(ts) FROM chain_rows WHERE underlying=?)",
                        (sym, sym))
    if not chain.empty:
        st.subheader(f"Option chain · expiry {chain['expiry'].iloc[0]}")
        wide = chain.pivot_table(index="strike", columns="side", values=["ltp", "oi", "iv", "delta"])
        wide.columns = [f"{s} {m}" for m, s in wide.columns]
        order = [c for c in ["CE oi", "CE iv", "CE delta", "CE ltp", "PE ltp", "PE delta", "PE iv", "PE oi"] if c in wide.columns]
        st.dataframe(wide[order].reset_index(), width="stretch", hide_index=True)
        oi = go.Figure()
        for side, color in (("CE", "#d62728"), ("PE", "#2ca02c")):
            d = chain[chain["side"] == side]
            oi.add_bar(x=d["strike"], y=d["oi"], name=f"{side} OI", marker_color=color)
        oi.update_layout(barmode="group", height=320, margin=dict(l=10, r=10, t=30, b=10))
        st.plotly_chart(oi, width="stretch")


# ---- next-day plan tab -------------------------------------------------------
def render_plan():
    st.caption("Built after the market closes (from 3:35 PM IST) from daily candles and today's option-chain data. "
               "Levels are conditional: act only if price actually breaks them tomorrow.")
    pdate, built, opts, eq = store.latest_plan()
    status = prep_status()
    building = status.get("state") == "running" and backend._alive(int(status.get("pid") or 0))
    c1, c2 = st.columns([3, 1])
    c1.write(f"**Plan for {pdate}** (built {str(built)[:16].replace('T', ' ')})" if pdate else "No plan built yet.")
    if c2.button("Build / refresh plan now", disabled=building):
        PREP_LOG.parent.mkdir(parents=True, exist_ok=True)
        PREP_STATUS.write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": 0}))
        p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.prep"], cwd=str(ROOT),
                             stdout=open(PREP_LOG, "w"), stderr=subprocess.STDOUT, start_new_session=True)
        PREP_STATUS.write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": p.pid}))
        time.sleep(2)
        st.rerun()
    if building:
        total, done = status.get("total") or 0, status.get("done") or 0
        st.progress(done / total if total else 0.02, text=f"Building the plan: {status.get('message', '')}")
        st.caption("This page refreshes by itself until the plan is ready (about 1–2 minutes).")
    elif status.get("state") == "running":
        st.error("The plan builder stopped unexpectedly. See the log below, then click the button to try again.")
    elif status.get("state") == "failed":
        st.error(f"Plan build failed: {status.get('message')}")
    elif status.get("state") == "done":
        st.success(status.get("message"))
    if PREP_LOG.exists() and PREP_LOG.stat().st_size:
        with st.expander("Plan builder log", expanded=status.get("state") in ("failed", "running") and not building):
            lines = [l for l in PREP_LOG.read_text(errors="ignore").splitlines()
                     if "NotOpenSSLWarning" not in l and "warnings.warn" not in l]
            st.code("\n".join(lines[-20:]), language=None, wrap_lines=True)
    if not pdate:
        return

    st.subheader("Options: tomorrow's breakout levels")
    f1, f2, f3 = st.columns(3)
    only_fit = f1.checkbox(f"Only lots that fit ₹{cfg['capital']:,}", value=True)
    only_idx = f2.checkbox("Indices only", value=False)
    only_edge = f3.checkbox("Hide 'No clear edge'", value=True)
    o = opts.copy()
    if not o.empty:
        if only_fit:
            o = o[o["fits_capital"] != "no"]
        if only_idx:
            o = o[o["underlying"].isin(["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"])]
        if only_edge:
            o = o[o["bias"] != "No clear edge"]
        st.dataframe(o, width="stretch", hide_index=True)
        if not o.empty:
            sym = st.selectbox("Explain a setup", list(o["underlying"]))
            r = o[o["underlying"] == sym].iloc[0]
            st.markdown(
                f"**{sym}** closed at {r['close']:,.2f}. Bias: **{r['bias']}**.\n\n"
                f"- If it trades **above {r['buy_ce_above']:,.2f}** after 9:30 → consider **BUY CE** (ATM). "
                f"Idea is wrong if it falls back below {r['ce_invalid_below']:,.2f}. Spot target ≈ {r['ce_target_spot']:,.2f}.\n"
                f"- If it trades **below {r['buy_pe_below']:,.2f}** after 9:30 → consider **BUY PE** (ATM). "
                f"Idea is wrong if it climbs back above {r['pe_invalid_above']:,.2f}. Spot target ≈ {r['pe_target_spot']:,.2f}.\n"
                f"- Lot size {r['lot_size']}, estimated 1-lot cost ₹{r['est_lot_cost'] if pd.notna(r['est_lot_cost']) else '?'} "
                f"(fits capital: {r['fits_capital']}).\n"
                + (f"- Notes: {r['notes']}\n" if r['notes'] else "")
                + "\nThe live tab will alert you with exact strike, entry, stop-loss and lots if the breakout happens.")
    else:
        st.write("No option setups.")

    st.subheader("Equity (cash stocks): breakout buy ideas")
    st.caption(f"Long only. Quantity sized so a stop-loss hit costs at most ₹{cfg['capital'] * cfg['risk']['risk_per_trade_pct'] / 100:,.0f} "
               f"and the position fits ₹{cfg['capital']:,}. Place a buy-stop above 'buy_above' only if it triggers.")
    if eq.empty:
        st.write("No equity setups met the rules for tomorrow.")
    else:
        st.dataframe(eq, width="stretch", hide_index=True)


# ---- logs tab -----------------------------------------------------------------
LEVEL_STYLE = {"ERROR": "background-color: rgba(220,38,38,0.25)", "WARNING": "background-color: rgba(234,179,8,0.20)",
               "SIGNAL": "background-color: rgba(34,197,94,0.25)", "INFO": ""}
LEVEL_ICON = {"ERROR": "🔴 Error", "WARNING": "🟠 Warning", "SIGNAL": "📣 Signal", "INFO": "🔵 Info"}


def render_logs():
    df = logview.load({"Collector": backend.LOG, "Plan builder": PREP_LOG})
    if df.empty:
        st.info("No log entries yet. They appear here as soon as the collector starts.")
        return
    st.caption("What the tool is doing, newest first. Times are IST. Errors are red, warnings yellow, trade signals green.")
    c = st.columns(4)
    c[0].metric("Entries", len(df))
    c[1].metric("Signals", int((df["level"] == "SIGNAL").sum()))
    c[2].metric("Warnings", int((df["level"] == "WARNING").sum()))
    c[3].metric("Errors", int((df["level"] == "ERROR").sum()))
    f1, f2, f3, f4 = st.columns([2, 2, 3, 1])
    src = f1.multiselect("Source", sorted(df["source"].unique()), default=sorted(df["source"].unique()))
    lv = f2.multiselect("Level", list(LEVEL_ICON), default=list(LEVEL_ICON),
                        format_func=lambda x: LEVEL_ICON[x])
    q = f3.text_input("Search", placeholder="e.g. NIFTY, failed, plan")
    n = f4.selectbox("Show", [100, 300, 1000], index=1)
    v = df[df["source"].isin(src) & df["level"].isin(lv)]
    if q:
        v = v[v["message"].str.contains(q, case=False, regex=False)]
    v = v.head(n)
    errs = v[v["level"] == "ERROR"]
    if not errs.empty:
        e = errs.iloc[0]
        st.error(f"Latest error ({e['time']}, {e['source']}):")
        st.code(e["message"], language=None, wrap_lines=True)
    show = v.assign(level=v["level"].map(LEVEL_ICON), message=v["message"].str.replace("\n", "  ⏎ ", regex=False))
    styles = [LEVEL_STYLE.get(x, "") for x in v["level"]]
    styled = show.style.apply(lambda col: styles, axis=0, subset=["level", "message"])
    st.dataframe(styled, width="stretch", hide_index=True, height=560,
                 column_config={"time": st.column_config.TextColumn("Time", width="small"),
                                "source": st.column_config.TextColumn("Source", width="small"),
                                "level": st.column_config.TextColumn("Level", width="small"),
                                "message": st.column_config.TextColumn("What happened", width="large")})


for name, tab in tabs.items():
    with tab:
        if name.startswith("📈"):
            render_live()
        elif name.startswith("🗓️"):
            render_plan()
        else:
            render_logs()

st.caption("Data source: Groww Trade API. Signals only; place trades yourself in Groww.")
_st = prep_status()
if _st.get("state") == "running" and backend._alive(int(_st.get("pid") or 0)) and not auto:
    time.sleep(3)
    st.rerun()
if auto:
    time.sleep(15)
    st.rerun()
