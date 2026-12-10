"""Dashboard. Run:  streamlit run dashboard/app.py   (or ./start.sh)
Starting the dashboard also starts the live collector in the background."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import time

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from algotrade import backend
from algotrade.config import ROOT, load_config
from algotrade.storage import Store

cfg = load_config()
st.set_page_config(page_title="AlgoTrade", layout="wide")
st.title("AlgoTrade · live market view")
st.caption("Signals only. This tool never places orders.")

# ---- backend (collector) control -------------------------------------------
@st.cache_resource
def _autostart():
    return backend.start()


_autostart()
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
    auto = st.checkbox("Auto-refresh every 15 s", value=True)
    with st.expander("Collector log", expanded=not pid):
        st.code(backend.tail() or "(no log yet)", language=None)

db = ROOT / cfg["storage"]["sqlite_path"]
if not db.exists():
    st.info("Starting up. Data will appear here once the collector has fetched it (market hours 09:15–15:30 IST).")
    if auto:
        time.sleep(15)
        st.rerun()
    st.stop()
store = Store(db)

latest = store.query(
    "SELECT * FROM chain_summary WHERE rowid IN (SELECT MAX(rowid) FROM chain_summary GROUP BY underlying)"
)
if latest.empty:
    st.info("Waiting for the first option chain snapshot (market hours only). Check the collector log on the left.")
    if auto:
        time.sleep(15)
        st.rerun()
    st.stop()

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
    st.dataframe(sig.drop(columns=["reason"]), use_container_width=True, hide_index=True)

st.subheader("F&O scanner (latest snapshot per underlying)")
st.dataframe(latest.sort_values("underlying"), use_container_width=True, hide_index=True)

sym = st.selectbox("Underlying", sorted(latest["underlying"]),
                   index=sorted(latest["underlying"]).index("NIFTY") if "NIFTY" in set(latest["underlying"]) else 0)
row = latest[latest["underlying"] == sym].iloc[0]
c = st.columns(6)
for col, (k, label) in zip(c, [("spot", "Spot"), ("atm", "ATM"), ("pcr", "PCR"), ("max_pain", "Max pain"),
                               ("support", "Put OI wall"), ("resistance", "Call OI wall")]):
    v = row[k]
    col.metric(label, "-" if pd.isna(v) else f"{v:,.2f}")

candles = store.query("SELECT * FROM candles_1m WHERE symbol=? ORDER BY start DESC LIMIT 375", (sym,)).iloc[::-1]
if not candles.empty:
    fig = go.Figure(go.Candlestick(x=candles["start"], open=candles["open"], high=candles["high"],
                                   low=candles["low"], close=candles["close"], name=sym))
    fig.update_layout(height=380, margin=dict(l=10, r=10, t=30, b=10), xaxis_rangeslider_visible=False)
    st.plotly_chart(fig, use_container_width=True)

chain = store.query("SELECT * FROM chain_rows WHERE underlying=? AND ts=(SELECT MAX(ts) FROM chain_rows WHERE underlying=?)",
                    (sym, sym))
if not chain.empty:
    st.subheader(f"Option chain · expiry {chain['expiry'].iloc[0]}")
    wide = chain.pivot_table(index="strike", columns="side", values=["ltp", "oi", "iv", "delta"])
    wide.columns = [f"{s} {m}" for m, s in wide.columns]
    order = [c for c in ["CE oi", "CE iv", "CE delta", "CE ltp", "PE ltp", "PE delta", "PE iv", "PE oi"] if c in wide.columns]
    st.dataframe(wide[order].reset_index(), use_container_width=True, hide_index=True)
    oi = go.Figure()
    for side, color in (("CE", "#d62728"), ("PE", "#2ca02c")):
        d = chain[chain["side"] == side]
        oi.add_bar(x=d["strike"], y=d["oi"], name=f"{side} OI", marker_color=color)
    oi.update_layout(barmode="group", height=320, margin=dict(l=10, r=10, t=30, b=10))
    st.plotly_chart(oi, use_container_width=True)

st.caption("Data source: Groww Trade API. Signals only; place trades yourself in Groww.")
if auto:
    time.sleep(15)
    st.rerun()
