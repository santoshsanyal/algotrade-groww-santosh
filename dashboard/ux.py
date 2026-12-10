"""Plain-language building blocks for the dashboard: recommendation cards, guide and glossary."""
from __future__ import annotations

import pandas as pd
import streamlit as st

GRADE_TEXT = {
    "A": ("Strong", "Many independent signals agree. Highest-quality setups."),
    "B": ("Good", "Most signals agree."),
    "C": ("Moderate", "Some signals agree; use a smaller size."),
    "-": ("Weak", "Not enough evidence to trade. Watch only."),
}

GLOSSARY = {
    "CE (Call option)": "Gains when the price goes UP. Buy a CE when you expect a rise.",
    "PE (Put option)": "Gains when the price goes DOWN. Buy a PE when you expect a fall.",
    "ATM (at the money)": "The option strike closest to the current price. Balanced cost and sensitivity.",
    "Lot": "Options and futures trade in fixed quantities called lots (e.g. NIFTY 1 lot = 65 units).",
    "Entry / trigger": "Only enter if the price actually crosses this level after 9:30 AM. No cross, no trade.",
    "Stop-loss (exit)": "If price reaches this level the idea is wrong. Exit immediately to keep the loss small.",
    "Target": "Where to book profit. Set at 2x the risk, so one win pays for two losses.",
    "Score / grade": "How much evidence supports the trade, from −100 (strong fall) to +100 (strong rise). "
                     "Grades: A strong, B good, C moderate, − weak.",
    "R (risk unit)": "Your planned loss on a trade. +2R means you made twice what you risked.",
    "Trend": "The general direction: UP, DOWN or SIDEWAYS, on daily and weekly charts.",
    "RSI": "Momentum from 0 to 100. Above 70 = overheated, below 30 = oversold.",
    "Support / resistance": "Price levels where buyers (support) or sellers (resistance) stepped in before.",
    "PCR (put-call ratio)": "Put open interest ÷ call open interest. Above 1 usually means traders expect support.",
    "OI (open interest)": "Number of open option/futures contracts. Rising OI with price shows conviction.",
    "Long / short buildup": "Futures: price up + OI up = fresh buying (bullish); price down + OI up = fresh selling.",
    "IV (implied volatility)": "How expensive options are. High IV = costly premiums that can shrink quickly.",
    "Spread": "Buy one option and sell a further one. Cheaper, and the maximum loss is fixed in advance.",
    "Market mood": "Overall fear vs greed in the market, from 0 (extreme fear) to 100 (extreme greed).",
}


def guide(cfg: dict) -> None:
    with st.expander("👋 New here? How to use this dashboard (1-minute read)", expanded=False):
        st.markdown(f"""
**What this tool does:** it studies the market and suggests trades. **It never places orders**: you decide and
place every trade yourself in the Groww app.

**Every evening (after 3:35 PM):** open **🗓️ Next-day plan → ⭐ Top picks**. Each card tells you:
1. **What to do**: e.g. *Buy a CE if NIFTY goes above 24,560*.
2. **Where to exit if wrong** (stop-loss) and **where to take profit** (target).
3. **How much to buy** and **how much you can lose**, based on your capital of ₹{cfg['capital']:,.0f}.
4. **Why it's recommended**, and **what could go wrong**.

**Next morning:** after 9:30 AM, only act if the price actually crosses the entry level. If it doesn't, skip it.

**During market hours:** the **📈 Live market** tab alerts you with the exact option, premium, stop-loss and target
when a breakout happens.

**Golden rules:** always use the stop-loss · never risk more than shown · grade A/B only when unsure ·
no trade is also a decision.
""")


def glossary() -> None:
    with st.expander("📖 What do these words mean?"):
        for k, v in GLOSSARY.items():
            st.markdown(f"**{k}**: {v}")


def split_reasons(text: str, bullish: bool) -> tuple[list[str], list[str], list[str]]:
    """Reasons are lines starting '+ ' (bullish evidence), '− ' (bearish) or '• ' (info).
    Returns (supporting, against, notes) relative to the trade direction."""
    plus, minus, notes = [], [], []
    for line in str(text or "").splitlines():
        line = line.strip()
        if line.startswith("+ "):
            plus.append(line[2:])
        elif line.startswith("− "):
            minus.append(line[2:])
        elif line.startswith("• "):
            notes.append(line[2:])
    return (plus, minus, notes) if bullish else (minus, plus, notes)


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def reasons_block(text: str, bullish: bool, n: int = 5) -> None:
    why, against, notes = split_reasons(text, bullish)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**✅ Why it's recommended**")
        st.markdown("\n".join(f"- {_cap(r)}" for r in why[:n]) or "- Few supporting signals")
    with c2:
        st.markdown("**⚠️ What could go wrong**")
        items = [_cap(r) for r in against[:n]] + [_cap(r) for r in notes[:2]]
        st.markdown("\n".join(f"- {r}" for r in items) or "- No major warning signs")


def _grade_badge(g: str) -> str:
    name, _ = GRADE_TEXT.get(g, GRADE_TEXT["-"])
    return {"A": "🟢", "B": "🟢", "C": "🟡"}.get(g, "⚪") + f" {name} ({'grade ' + g if g != '-' else 'watch only'})"


def _money(v) -> str:
    return "–" if v is None or (isinstance(v, float) and pd.isna(v)) else f"₹{v:,.0f}"


def fno_card(r: pd.Series, cfg: dict, key: str) -> None:
    bullish = r["score"] >= 0
    side = "CE (call)" if bullish else "PE (put)"
    lvl = r["buy_ce_above"] if bullish else r["buy_pe_below"]
    stop = r["ce_exit_if_below"] if bullish else r["pe_exit_if_above"]
    tgt = r["ce_spot_target"] if bullish else r["pe_spot_target"]
    with st.container(border=True):
        st.markdown(f"### {'📈' if bullish else '📉'} {r['underlying']}: buy {side}")
        st.caption(f"{_grade_badge(r['grade'])} · score {r['score']:+.0f}/100 · closed at {r['close']:,.2f}")
        st.markdown(f"**Plan:** after 9:30 AM, if **{r['underlying']}** trades **{'above' if bullish else 'below'} "
                    f"{lvl:,.2f}**, buy the ATM **{side}**. Exit if {r['underlying']} goes "
                    f"{'back below' if bullish else 'back above'} **{stop:,.2f}**. Take profit near **{tgt:,.2f}**.")
        c = st.columns(4)
        c[0].metric("Entry (price crosses)", f"{lvl:,.2f}")
        c[1].metric("Stop-loss (exit if)", f"{stop:,.2f}")
        c[2].metric("Target", f"{tgt:,.2f}")
        lot_cost = r.get("est_lot_cost")
        c[3].metric("1 lot costs about", _money(lot_cost), help=f"Lot size {r.get('lot_size')}")
        oi_block(r)
        if r.get("fits_capital") == "no":
            msg = f"1 lot costs more than your ₹{cfg['capital']:,.0f} limit."
            if pd.notna(r.get("spread")):
                msg += (f" Cheaper fixed-risk option: **{r['spread']}**, max loss {_money(r['spread_max_loss'])}, "
                        f"max profit {_money(r['spread_max_profit'])}.")
            st.warning(msg)
        reasons_block(r["reasons"], bullish)


def _num(v, fmt="{:,.0f}"):
    return "–" if v is None or (isinstance(v, float) and pd.isna(v)) else fmt.format(v)


def oi_block(r: pd.Series) -> None:
    """Open interest summary for an F&O card."""
    if r.get("pcr") is None or pd.isna(r.get("pcr")):
        st.caption(f"📊 **Open interest:** {r.get('oi_view') or 'not available'}")
        return
    pcr = float(r["pcr"])
    mood = "more puts than calls written (traders expect support)" if pcr > 1.1 else \
        "more calls than puts written (traders expect a ceiling)" if pcr < 0.8 else "balanced"
    c = st.columns(4)
    c[0].metric("PCR (put/call OI)", f"{pcr:.2f}", help=mood)
    c[1].metric("Biggest call OI (ceiling)", _num(r.get("call_oi_wall")),
                help="Strike where most calls are open: sellers often defend it as resistance")
    c[2].metric("Biggest put OI (floor)", _num(r.get("put_oi_wall")),
                help="Strike where most puts are open: often acts as support")
    c[3].metric("Max pain", _num(r.get("max_pain")), help="Price at which option buyers lose the most at expiry")
    lines = [f"**Option OI today:** {r.get('oi_view')}"]
    if r.get("call_oi_change") is not None and pd.notna(r.get("call_oi_change")) and r.get("call_oi_change") != 0:
        lines.append(f"call OI {r['call_oi_change']:+,.0f}, put OI {r['put_oi_change']:+,.0f} during the day")
    if r.get("futures_buildup") is not None and pd.notna(r.get("futures_buildup")):
        lines.append(f"**Futures:** {r['futures_buildup']}"
                     + (f" (OI {r['futures_oi_change_%']:+.1f}%)" if pd.notna(r.get('futures_oi_change_%')) else ""))
    st.caption("📊 " + " · ".join(lines))


def share_card(r: pd.Series, cfg: dict, key: str) -> None:
    bullish = r["action"].replace("Watch: ", "").startswith("BUY")
    watch = r["action"].startswith("Watch")
    with st.container(border=True):
        title = "buy" if bullish else "sell (intraday only)"
        st.markdown(f"### {'📈' if bullish else '📉'} {r['symbol']}: {'watch to ' if watch else ''}{title}")
        st.caption(f"{_grade_badge(r['grade'])} · score {r['score']:+.0f}/100 · closed at ₹{r['close']:,.2f}"
                   + (" · also has F&O" if r.get("in_fno") == "yes" else ""))
        st.markdown(f"**Plan:** if it trades **{'above' if bullish else 'below'} ₹{r['entry']:,.2f}** after 9:30 AM, "
                    f"{'buy' if bullish else 'sell'} **{r['qty']} share(s)**. Stop-loss **₹{r['stop_loss']:,.2f}**, "
                    f"target **₹{r['target']:,.2f}**." if r["qty"] >= 1 else
                    f"**Plan:** entry {'above' if bullish else 'below'} ₹{r['entry']:,.2f}, stop ₹{r['stop_loss']:,.2f}, "
                    f"target ₹{r['target']:,.2f}. {r.get('note', '')}.")
        c = st.columns(4)
        c[0].metric("Entry", f"₹{r['entry']:,.2f}")
        c[1].metric("Stop-loss", f"₹{r['stop_loss']:,.2f}")
        c[2].metric("Target", f"₹{r['target']:,.2f}")
        c[3].metric("Max loss if stopped", _money(r["risk_rupees"]) if r["qty"] >= 1 else "–",
                    help=f"Uses {_money(r['capital_used'])} of your capital")
        reasons_block(r["reasons"], bullish)


def commodity_card(r: pd.Series, key: str) -> None:
    bullish = r["score"] >= 0
    lvl = r["buy_above"] if bullish else r["sell_below"]
    stop = r["buy_exit_below"] if bullish else r["sell_exit_above"]
    tgt = r["buy_target"] if bullish else r["sell_target"]
    with st.container(border=True):
        st.markdown(f"### {'📈' if bullish else '📉'} {r['commodity']}: {'buy' if bullish else 'sell'}")
        st.caption(f"{_grade_badge(r['grade'])} · {r['contract']} · expiry {r['expiry']} · lot {r['lot_size']}")
        c = st.columns(3)
        c[0].metric("Entry", f"{lvl:,.2f}")
        c[1].metric("Stop-loss", f"{stop:,.2f}")
        c[2].metric("Target", f"{tgt:,.2f}")
        reasons_block(r["reasons"], bullish)


def signal_card(r: pd.Series) -> None:
    take = r["status"] == "TAKE"
    with st.container(border=True):
        st.markdown(f"### {'🔔' if take else '⏸️'} {r['action']} {r['trading_symbol']}  ·  {str(r['time'])[11:16]}")
        c = st.columns(5)
        c[0].metric("Buy near (premium)", f"₹{r['entry']:,.2f}")
        c[1].metric("Stop-loss", f"₹{r['stop_loss']:,.2f}")
        c[2].metric("Target", f"₹{r['target']:,.2f}")
        c[3].metric("Lots", int(r["lots"]))
        c[4].metric("Exit by", r["exit_by"])
        st.markdown(f"**✅ Why:** {r['reason']}")
        if not take:
            st.warning(f"Skipped for your account: {r['status'].replace('SKIP: ', '')}")
