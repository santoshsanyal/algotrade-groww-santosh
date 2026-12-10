"""Read-only dashboard. Run:  streamlit run dashboard/app.py
Reads the SQLite file written by `python -m algotrade.live`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from algotrade.config import ROOT, load_config
from algotrade.storage import Store

cfg = load_config()
st.set_page_config(page_title="AlgoTrade (read-only)", layout="wide")
st.title("AlgoTrade · live market view")
st.caption("Phase 1: read-only. No signals or orders yet.")

db = ROOT / cfg["storage"]["sqlite_path"]
if not db.exists():
    st.warning("No data yet. Start the collector: `python -m algotrade.live`")
    st.stop()
store = Store(db)

latest = store.query(
    "SELECT * FROM chain_summary WHERE rowid IN (SELECT MAX(rowid) FROM chain_summary GROUP BY underlying)"
)
if latest.empty:
    st.info("Waiting for the first option chain snapshot (market hours only).")
    st.stop()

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

st.caption("Refresh the page to update. Data source: Groww Trade API.")
