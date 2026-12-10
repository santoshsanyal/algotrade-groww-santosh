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
from dashboard import ux
from algotrade.config import ROOT, load_config
from algotrade.storage import Store
from algotrade.timeutil import is_market_open

cfg = load_config()
st.set_page_config(page_title="AlgoTrade", layout="wide")
st.title("AlgoTrade")
ux.guide(cfg)
st.caption(f"Signals only. This tool never places orders. Capital ₹{cfg['capital']:,.0f} · "
           f"risk per trade ₹{cfg['capital'] * cfg['risk']['risk_per_trade_pct'] / 100:,.0f}")


# ---- backend (collector) control -------------------------------------------
@st.cache_resource
def _autostart():
    import os

    if os.environ.get("ALGOTRADE_NO_AUTOSTART"):   # used by automated tests
        return None
    return backend.start()


_autostart()
PREP_LOG = backend.DATA / "prep.log"
PREP_STATUS = backend.DATA / "prep_status.json"


def prep_status() -> dict:
    try:
        return json.loads(PREP_STATUS.read_text())
    except Exception:
        return {}


def prep_running(status: dict) -> bool:
    """A build is in progress only if its process is alive and it reported progress in the last 5 minutes."""
    if status.get("state") != "running" or not backend._alive(int(status.get("pid") or 0)):
        return False
    try:
        from datetime import datetime

        from algotrade.timeutil import now_ist

        return (now_ist() - datetime.fromisoformat(status["updated"])).total_seconds() < 300
    except Exception:
        return True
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
    ux.glossary()
    with st.expander("⚙️ Capital and risk"):
        cap = st.number_input("Trading capital (₹)", min_value=1000, value=int(cfg["capital"]), step=1000)
        rpt = st.number_input("Max risk per trade (% of capital)", 0.1, 20.0, float(cfg["risk"]["risk_per_trade_pct"]), 0.5)
        dml = st.number_input("Stop for the day after losing (%)", 0.5, 30.0, float(cfg["risk"]["daily_max_loss_pct"]), 0.5)
        st.caption(f"= up to ₹{cap * rpt / 100:,.0f} risk per trade, ₹{cap * dml / 100:,.0f} per day")
        if st.button("Save"):
            from algotrade.config import save_settings

            save_settings(cap, rpt, dml)
            if pid:   # the collector reads the settings at start, so restart it to size live alerts with them
                backend.stop()
                backend.start()
            st.session_state["saved_msg"] = (f"Saved: capital ₹{cap:,.0f}, risk ₹{cap * rpt / 100:,.0f} per trade. "
                                             "Plan quantities are updated"
                                             + (" and the collector was restarted." if pid else "."))
            st.rerun()
        if st.session_state.get("saved_msg"):
            st.success(st.session_state.pop("saved_msg"))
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
    st.subheader("🔔 Live trade alerts today")
    st.caption("When a stock or index breaks out, you get the exact option to buy, the premium, stop-loss and target. "
               "Place the trade yourself in Groww. Newest first.")
    sig = store.query("SELECT * FROM signals WHERE substr(time,1,10)=date('now','+330 minutes') ORDER BY time DESC")
    if sig.empty:
        st.info("No breakout yet today. Alerts appear here automatically between 9:30 AM and 2:45 PM.")
    else:
        take = sig[sig["status"] == "TAKE"]
        for _, r in (take if not take.empty else sig).head(3).iterrows():
            ux.signal_card(r)
        with st.expander(f"All {len(sig)} alerts today (table)"):
            st.dataframe(sig, width="stretch", hide_index=True)

    st.subheader("Market scanner (latest option data per symbol)")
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
        st.plotly_chart(fig)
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
        st.plotly_chart(oi)


# ---- next-day plan tab -------------------------------------------------------
def render_plan():
    st.caption("Built after the market closes (from 3:35 PM IST) from daily candles and today's option-chain data. "
               "Levels are conditional: act only if price actually breaks them tomorrow.")
    pdate, built, fno, shares, track = store.latest_plan()
    from algotrade.prep import resize_plan

    fno, shares = resize_plan(fno, shares, cfg)   # sizes always follow the current sidebar settings
    status = prep_status()
    building = prep_running(status)
    c1, c2 = st.columns([3, 1])
    c1.write(f"**Plan for {pdate}** (built {str(built)[:16].replace('T', ' ')})" if pdate else "No plan built yet.")
    if c2.button("Build / refresh plan now", disabled=building):
        PREP_LOG.parent.mkdir(parents=True, exist_ok=True)
        PREP_STATUS.write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": 0}))
        p = subprocess.Popen([sys.executable, "-u", "-m", "algotrade.prep"], cwd=str(ROOT),
                             stdout=open(PREP_LOG, "w"), stderr=subprocess.STDOUT, start_new_session=True)
        from algotrade.timeutil import now_ist

        PREP_STATUS.write_text(json.dumps({"state": "running", "message": "Starting ...", "pid": p.pid,
                                           "updated": now_ist().isoformat()}))
        time.sleep(2)
        st.rerun()
    if building:
        total, done = status.get("total") or 0, status.get("done") or 0
        st.progress(done / total if total else 0.02, text=f"Building the plan: {status.get('message', '')}")
        st.caption("This page refreshes every 10 seconds until the plan is ready (first build 10–15 minutes, later ones a few minutes).")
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
    render_mood(store.latest_mood())
    sub = st.tabs(["⭐ Top picks", "📊 All F&O ideas", "🏦 All share ideas", "🛢️ Commodities", "🧪 Track record",
                   "🔍 Chart a symbol"])
    with sub[0]:
        render_top(fno, shares, track)
    with sub[1]:
        render_fno(fno)
    with sub[2]:
        render_shares(shares)
    with sub[3]:
        render_commodities(store.plan_table("plan_commodities"))
    with sub[4]:
        render_track(track)
    with sub[5]:
        render_deep(fno, shares)


def render_mood(m: dict):
    if not m or m.get("value") is None:
        return
    v = m["value"]
    c1, c2 = st.columns([1, 2])
    with c1:
        fig = go.Figure(go.Indicator(
            mode="gauge+number", value=v, number={"suffix": "/100"},
            title={"text": f"Market mood: {m['zone']}"},
            gauge={"axis": {"range": [0, 100]}, "bar": {"color": "#e5e7eb", "thickness": 0.25},
                   "steps": [{"range": [0, 25], "color": "#b91c1c"}, {"range": [25, 45], "color": "#f97316"},
                             {"range": [45, 55], "color": "#a3a3a3"}, {"range": [55, 75], "color": "#84cc16"},
                             {"range": [75, 100], "color": "#15803d"}]}))
        fig.update_layout(height=260, margin=dict(l=20, r=20, t=50, b=10))
        st.plotly_chart(fig)
    with c2:
        st.markdown(f"**What it means for tomorrow:** {m.get('advice', '')}")
        st.caption("0–25 Extreme Fear · 25–45 Fear · 45–55 Neutral · 55–75 Greed · 75–100 Extreme Greed. "
                   "Scores of all setups are tilted up to ±5 points in the market's direction.")
        comp = pd.DataFrame(m.get("components", []))
        if not comp.empty:
            comp = comp.rename(columns={"component": "Reading", "reading": "0 fear … 100 greed", "detail": "Detail"})
            st.dataframe(comp, width="stretch", hide_index=True)


def _reasons(text):
    icons = {"+ ": "🟢 ", "− ": "🔴 ", "• ": "🔵 "}
    lines = [icons.get(r[:2], "") + (r[2:] if r[:2] in icons else r) for r in str(text or "").splitlines() if r.strip()]
    st.markdown("  \n".join(lines) or "–")


def render_top(fno, shares, track):
    st.markdown("The **strongest trade ideas for the next session**, with a plain explanation for each. "
                "Act only if the entry level actually breaks after 9:30 AM.")
    if not track.empty:
        t = track[track["triggered"] > 0]
        if not t.empty:
            tot = t["triggered"].sum()
            wr = (t["win_rate_%"] * t["triggered"]).sum() / tot
            ar = (t["avg_R"] * t["triggered"]).sum() / tot
            st.info(f"📊 **Track record:** on the last {cfg['shares']['backtest_days']} trading days, setups like these "
                    f"triggered {tot} times and won **{wr:.0f}%** of the time, averaging **{ar:+.2f}R** per trade "
                    f"(R = the amount you risk). Past results don't guarantee future ones.")
    st.markdown("## 🎯 Options (F&O)")
    f = fno[(fno["grade"].isin(["A", "B"])) & (fno["bias"] != "No clear edge")] if not fno.empty else fno
    if f.empty and not fno.empty:
        st.caption("No strong option idea for tomorrow. Best available (weaker evidence):")
        f = fno[fno["bias"] != "No clear edge"]
    if fno.empty:
        st.write("No F&O analysis available.")
    for i, (_, r) in enumerate(f.head(5).iterrows()):
        ux.fno_card(r, cfg, key=f"top_f{i}")
    st.markdown("## 🏦 Shares")
    if shares.empty:
        explain_empty_shares()
        return
    stocks = shares[shares.get("type", "Stock") == "Stock"] if "type" in shares else shares
    etfs = shares[shares["type"] == "ETF"] if "type" in shares else shares.iloc[0:0]
    if "fits_capital" in stocks and (stocks["fits_capital"] == "yes").any():
        stocks = stocks[stocks["fits_capital"] == "yes"]   # top picks: only shares you can actually buy
    sh = stocks[stocks["grade"].isin(["A", "B"])]
    if sh.empty and not stocks.empty:
        st.caption("No strong share idea for tomorrow. Best available (weaker evidence, use a smaller size):")
        sh = stocks
    st.caption(f"Top {min(8, len(sh))} of {len(stocks)} ranked stocks that fit your ₹{cfg['capital']:,.0f}. "
               "See **🏦 All share ideas** for the full list (untick 'Only ones that fit' to see costlier shares).")
    for i, (_, r) in enumerate(sh.head(8).iterrows()):
        ux.share_card(r, cfg, key=f"top_s{i}")
    if not etfs.empty:
        st.markdown("## 🧺 ETFs (index / sector / gold & silver funds)")
        st.caption("ETFs move slowly and smoothly, so they often score high; they're listed separately so they don't "
                   "crowd out individual stocks.")
        for i, (_, r) in enumerate(etfs[etfs["grade"].isin(["A", "B"])].head(3).iterrows()):
            ux.share_card(r, cfg, key=f"top_e{i}")


def render_fno(fno):
    if fno.empty:
        st.write("No F&O analysis available.")
        return
    st.markdown(f"Every F&O index and stock ({len(fno)}), strongest first. Each card says what to do and why.")
    f1, f2, f3, f4 = st.columns(4)
    fit = f1.checkbox(f"Only affordable with ₹{cfg['capital']:,.0f}", value=False,
                      help="Single option or a fixed-risk spread fits your capital")
    grades = f2.multiselect("Strength", ["A", "B", "C", "-"], default=["A", "B", "C"],
                            format_func=lambda g: ux.GRADE_TEXT[g][0])
    direction = f3.selectbox("Direction", ["Both", "Bullish (CE)", "Bearish (PE)"])
    q = f4.text_input("Search symbol", key="fno_q")
    v = fno[fno["grade"].isin(grades)]
    if direction.startswith("Bullish"):
        v = v[v["score"] >= 0]
    elif direction.startswith("Bearish"):
        v = v[v["score"] < 0]
    if fit:
        v = v[(v["fits_capital"] != "no") | v["spread"].notna()]
    if q:
        v = v[v["underlying"].str.contains(q.upper())]
    n = st.slider("How many to show", 5, 50, 10, key="fno_n") if len(v) > 5 else len(v)
    st.caption(f"Showing {min(n, len(v))} of {len(v)}")
    for i, (_, r) in enumerate(v.head(n).iterrows()):
        ux.fno_card(r, cfg, key=f"fno{i}")
    with st.expander("Show the full table (all columns)"):
        st.dataframe(v.drop(columns=["reasons"]), width="stretch", hide_index=True)


def explain_empty_shares():
    stats = store.latest_mood().get("stats", {})
    st.warning("No shares in this plan. " + (
        f"Shares in Groww's list: {stats.get('shares_in_list', '?')}, data downloaded: {stats.get('downloaded', '?')}, "
        f"analysed: {stats.get('analysed', '?')}, skipped for low trading value: {stats.get('low_turnover', '?')}, "
        f"failed downloads: {stats.get('failed_download', '?')}. " if stats else "This plan was built by an older version. ")
        + "Click Build / refresh plan now, and if it's still empty, send a screenshot of the 📜 Logs tab.")


def render_shares(shares):
    if shares.empty:
        explain_empty_shares()
        return
    st.markdown(f"Buy (or intraday sell) ideas for liquid NSE shares, strongest first. Quantities are sized so a "
                f"stop-loss costs at most **₹{cfg['capital'] * cfg['risk']['risk_per_trade_pct'] / 100:,.0f}** and the buy "
                f"fits your **₹{cfg['capital']:,.0f}**.")
    f1, f2, f3, f4 = st.columns(4)
    grades = f1.multiselect("Strength", ["A", "B", "C", "-"], default=["A", "B", "C", "-"], key="sh_g",
                            format_func=lambda g: ux.GRADE_TEXT[g][0])
    direction = f2.selectbox("Direction", ["Buy ideas", "Sell ideas (intraday)", "Both"], key="sh_dir")
    only_fit = f3.checkbox(f"Only ones that fit ₹{cfg['capital']:,.0f}", value=True)
    only_fno = f3.checkbox("F&O stocks only", value=False)
    q = f4.text_input("Search symbol", key="sh_q")
    kind = f4.selectbox("Show", ["Stocks only", "ETFs only", "Stocks and ETFs"], key="sh_kind")
    v = shares[shares["grade"].isin(grades)]
    if "type" in v:
        if kind == "Stocks only":
            v = v[v["type"] == "Stock"]
        elif kind == "ETFs only":
            v = v[v["type"] == "ETF"]
    if direction.startswith("Buy"):
        v = v[v["action"].str.replace("Watch: ", "").str.startswith("BUY")]
    elif direction.startswith("Sell"):
        v = v[v["action"].str.replace("Watch: ", "").str.startswith("SELL")]
    if only_fno:
        v = v[v["in_fno"] == "yes"]
    if only_fit and "fits_capital" in v:
        v = v[v["fits_capital"] == "yes"]
    if q:
        v = v[v["symbol"].str.contains(q.upper())]
    if v.empty:
        st.info("Nothing matches these filters. Try including 'Moderate' or 'Weak', or untick 'Only ones that fit'.")
        return
    n = st.slider("How many to show", 5, 200, 20, key="sh_n") if len(v) > 5 else len(v)
    st.caption(f"Showing {min(n, len(v))} of {len(v)}")
    for i, (_, r) in enumerate(v.head(n).iterrows()):
        ux.share_card(r, cfg, key=f"sh{i}")
    with st.expander("Show the full table (all columns)"):
        st.dataframe(v.drop(columns=["reasons"]), width="stretch", hide_index=True)


def render_commodities(c):
    st.markdown("MCX commodity futures (crude oil, gold, silver, natural gas, metals). Guidance only: Groww's API "
                "doesn't support MCX trading yet, so place these in the Groww app.")
    if c.empty:
        st.info("No commodity data in this plan. Groww didn't return MCX data (see the 📜 Logs tab for the reason).")
        return
    for i, (_, r) in enumerate(c.head(10).iterrows()):
        ux.commodity_card(r, key=f"cm{i}")
    with st.expander("Show the full table"):
        st.dataframe(c.drop(columns=["reasons"]), width="stretch", hide_index=True)


def render_track(track):
    st.caption("How the same setups did on past data: for each past day with a setup, the next day is simulated "
               "(entry only if the level breaks; stop assumed hit first if both stop and target are touched; "
               "otherwise exit at the close; ~0.1% costs). R = multiples of the planned risk. "
               "This is the share/index move, not option P&L, and past results don't guarantee future ones.")
    if track.empty:
        st.write("No track record yet.")
        return
    st.dataframe(track, width="stretch", hide_index=True)
    bad = track[(track["triggered"] >= 10) & (track["avg_R"] <= 0)]
    if not bad.empty:
        st.warning("Setups with a negative average lately: " + ", ".join(
            f"{r.setup}/{r.side} grade {r.grade}" for r in bad.itertuples()) + ". Be extra selective with these.")


def render_deep(fno, shares):
    from algotrade.analysis import analyse

    syms = sorted(set(store.query("SELECT DISTINCT symbol FROM daily_candles")["symbol"]))
    if not syms:
        st.write("No daily data cached yet.")
        return
    sym = st.selectbox("Symbol", syms, index=syms.index("NIFTY") if "NIFTY" in syms else 0, key="deep_sym")
    df = store.load_daily(sym)
    bench = store.load_daily("NIFTY") if sym != "NIFTY" else None
    a = analyse(df, bench)
    if not a:
        st.write("Not enough history for this symbol yet.")
        return
    c = st.columns(6)
    for col, (label, val) in zip(c, [("Score", f"{a['score']:+.0f} ({a['grade']})"), ("Trend", f"{a['trend_daily']} / wk {a['trend_weekly']}"),
                                     ("RSI", f"{a['rsi']:.0f}"), ("ADX", f"{a['adx']:.0f}"),
                                     ("ATR", f"{a['atr_pct']:.1f}%"),
                                     ("vs NIFTY 20d", f"{a['rs20']:+.1f}%" if a["rs20"] is not None else "–")]):
        col.metric(label, val)
    d = df.tail(130)
    from algotrade import indicators as ind
    fig = go.Figure(go.Candlestick(x=d["time"], open=d["open"], high=d["high"], low=d["low"], close=d["close"], name=sym))
    fig.add_scatter(x=d["time"], y=ind.ema(df["close"], 20).tail(130), name="EMA20", line=dict(width=1))
    fig.add_scatter(x=d["time"], y=ind.ema(df["close"], 50).tail(130), name="EMA50", line=dict(width=1))
    for y, name, color in [(a["support"], "support", "#2ca02c"), (a["resistance"], "resistance", "#d62728"),
                           (a["long_entry"], "buy above", "#1f77b4"), (a["short_entry"], "sell below", "#ff7f0e")]:
        if y:
            fig.add_hline(y=y, line_dash="dot", line_color=color, annotation_text=f"{name} {y:,.2f}")
    fig.update_layout(height=480, margin=dict(l=10, r=10, t=30, b=10), xaxis_rangeslider_visible=False)
    st.plotly_chart(fig)
    st.markdown(f"**Patterns:** {a['patterns'] or 'none'} · **Volume** {a['vol_ratio']:.1f}x average" if a["vol_ratio"] else
                f"**Patterns:** {a['patterns'] or 'none'}")
    ux.reasons_block(a["reasons"], a["score"] >= 0)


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
if prep_running(prep_status()) and not auto:
    time.sleep(10)   # refresh progress while a plan is being built; stops by itself when it's done
    st.rerun()
if auto:
    time.sleep(15)
    st.rerun()
