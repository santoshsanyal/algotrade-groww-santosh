"""Track record of the next-day setups, measured on past daily data.

For each past day where analyse() produced a LONG / SHORT setup, the next session is simulated:
- the trade triggers only if the next day trades through the entry (buy-stop / sell-stop);
- if the stop and the target are both hit that day, the stop is assumed first (conservative);
- otherwise exit at the day's close (intraday).
Gap fills use the next day's open. Where Groww didn't send it, clean_ohlc's estimate (the previous close, kept inside
the day's range) is used, so a day that gapped past the entry and then traded back through it fills at the entry.
Results are in R (multiples of the planned risk), after ~0.1% costs/slippage.
This measures the *underlying* move; option P&L will differ (time decay, IV, spreads).
"""
from __future__ import annotations

import pandas as pd

from .analysis import analyse

COST_PCT = 0.1
MAX_GAP = 0.20          # a >20% overnight jump is a split/bonus or a bad candle, not a tradable move
MIN_RISK_PCT = 0.15     # stops closer than 0.15% of price make R meaningless (bad or frozen candles)


def simulate_next_day(a: dict, nxt: pd.Series, side: str) -> float | None:
    """R multiple of the next-day trade, or None if it never triggered."""
    o, h, l, c = (float(nxt[k]) for k in ("open", "high", "low", "close"))
    if side == "LONG":
        entry, stop, target = a["long_entry"], a["long_stop"], a["long_target"]
        risk = entry - stop
        if risk <= 0 or h < entry:
            return None
        fill = max(entry, o)
        cost = fill * COST_PCT / 100
        if l <= stop:
            exit_ = min(stop, o) if o < stop else stop
        elif h >= target:
            exit_ = target
        else:
            exit_ = c
        return (exit_ - fill - cost) / risk
    entry, stop, target = a["short_entry"], a["short_stop"], a["short_target"]
    risk = stop - entry
    if risk <= 0 or l > entry:
        return None
    fill = min(entry, o)
    cost = fill * COST_PCT / 100
    if h >= stop:
        exit_ = max(stop, o) if o > stop else stop
    elif l <= target:
        exit_ = target
    else:
        exit_ = c
    return (fill - exit_ - cost) / risk


def backtest_symbol(df: pd.DataFrame, bench: pd.DataFrame | None, days: int = 60) -> list[dict]:
    from .candles import clean_ohlc

    df = clean_ohlc(df.copy())
    out = []
    t = pd.to_datetime(df["time"])
    bt = pd.to_datetime(bench["time"]) if bench is not None else None
    for i in range(max(60, len(df) - 1 - days), len(df) - 1):
        nxt, cur = df.iloc[i + 1], df.iloc[i]
        try:
            if abs(float(nxt["open"]) / float(cur["close"]) - 1) > MAX_GAP or (t.iloc[i + 1] - t.iloc[i]).days > 10:
                continue
        except (ZeroDivisionError, ValueError, TypeError):
            continue
        hist = df.iloc[max(0, i - 259): i + 1]
        b = bench[bt.dt.date <= t.iloc[i].date()].tail(260) if bench is not None else None
        a = analyse(hist, b)
        if not a or a["setup"] == "NONE":
            continue
        sides = ["LONG", "SHORT"] if a["setup"] == "BOTH" else [a["setup"]]
        for side in sides:
            e, st = (a["long_entry"], a["long_stop"]) if side == "LONG" else (a["short_entry"], a["short_stop"])
            if not e or abs(e - st) / e * 100 < MIN_RISK_PCT:
                continue
            r = simulate_next_day(a, nxt, side)
            out.append({"date": str(t.iloc[i].date()), "side": side, "setup": a["setup"], "grade": a["grade"],
                        "triggered": r is not None, "r": r})
    return out


def summarise(trades: pd.DataFrame) -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame()
    rows = []
    for (setup, side, grade), g in trades.groupby(["setup", "side", "grade"]):
        trig = g[g["triggered"]]
        rows.append({
            "setup": setup, "side": side, "grade": grade, "signals": len(g), "triggered": len(trig),
            "trigger_rate_%": round(100 * len(trig) / len(g), 1),
            "win_rate_%": round(100 * (trig["r"] > 0).mean(), 1) if len(trig) else None,
            "avg_R": round(trig["r"].mean(), 2) if len(trig) else None,
            "total_R": round(trig["r"].sum(), 1) if len(trig) else None,
        })
    return pd.DataFrame(rows).sort_values(["setup", "side", "grade"]).reset_index(drop=True)
