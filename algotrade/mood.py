"""Market Mood: one 0-100 reading of fear vs greed for the Indian market (our own gauge).

Each component is scaled to 0 (fear) .. 100 (greed); the mood is their average over the
components that have data. Zones: 0-25 Extreme Fear, 25-45 Fear, 45-55 Neutral,
55-75 Greed, 75-100 Extreme Greed.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import indicators as ind


def _scale(x: float, lo: float, hi: float) -> float:
    return float(np.clip((x - lo) / (hi - lo) * 100, 0, 100))


def zone(v: float) -> str:
    return ("Extreme Fear" if v < 25 else "Fear" if v < 45 else "Neutral" if v <= 55
            else "Greed" if v <= 75 else "Extreme Greed")


def market_mood(nifty: pd.DataFrame | None, vix: pd.DataFrame | None, nifty_pcr: float | None,
                analysed: dict[str, dict]) -> dict:
    comps: dict[str, tuple[float, str]] = {}
    if nifty is not None and len(nifty) >= 60:
        c = nifty["close"].astype(float)
        e50 = ind.ema(c, 50).iloc[-1]
        e200 = ind.ema(c, 200 if len(c) >= 200 else 100).iloc[-1]
        d = (c.iloc[-1] / e50 - 1) * 100
        comps["NIFTY vs 50-day average"] = (_scale(d, -5, 5), f"{d:+.1f}% from its 50-day average")
        d2 = (c.iloc[-1] / e200 - 1) * 100
        comps["NIFTY vs long-term average"] = (_scale(d2, -8, 8), f"{d2:+.1f}% from its long-term average")
        r20 = (c.iloc[-1] / c.iloc[-21] - 1) * 100
        comps["NIFTY 20-day momentum"] = (_scale(r20, -6, 6), f"{r20:+.1f}% in 20 trading days")
    if vix is not None and len(vix) >= 30:
        v = vix["close"].astype(float)
        pct = float((v.tail(250) <= v.iloc[-1]).mean() * 100)
        comps["India VIX (fear index)"] = (100 - pct, f"VIX {v.iloc[-1]:.1f}, higher than {pct:.0f}% of the past year")
    if nifty_pcr is not None and not pd.isna(nifty_pcr):
        comps["NIFTY put-call ratio"] = (_scale(nifty_pcr, 0.6, 1.4), f"PCR {nifty_pcr:.2f}")
    shares = [a for a in analysed.values() if a]
    if len(shares) >= 20:
        adv = sum(1 for a in shares if a["change_pct"] > 0)
        dec = sum(1 for a in shares if a["change_pct"] < 0)
        ratio = adv / max(adv + dec, 1) * 100
        comps["Advances vs declines today"] = (ratio, f"{adv} up, {dec} down")
        p50 = np.mean([a["close"] > a["ema50"] for a in shares]) * 100
        comps["Stocks above 50-day average"] = (_scale(p50, 20, 80), f"{p50:.0f}% of stocks")
        p200 = np.mean([a["close"] > a["ema_long"] for a in shares]) * 100
        comps["Stocks above long-term average"] = (_scale(p200, 20, 80), f"{p200:.0f}% of stocks")
        hi = sum(1 for a in shares if a["close"] >= 0.98 * a["high_52w"])
        lo = sum(1 for a in shares if a["close"] <= 1.02 * a["low_52w"])
        comps["New highs vs new lows"] = (hi / max(hi + lo, 1) * 100 if hi + lo else 50.0,
                                          f"{hi} near their high, {lo} near their low")
    if not comps:
        return {"value": None, "zone": "Unknown", "components": []}
    value = float(np.mean([v for v, _ in comps.values()]))
    return {"value": round(value, 1), "zone": zone(value),
            "components": [{"component": k, "reading": round(v, 0), "detail": d} for k, (v, d) in comps.items()]}


def tilt(value: float | None) -> float:
    """Score adjustment from the mood: up to +/-5 in the market's direction (0 when Neutral/unknown)."""
    if value is None:
        return 0.0
    return float(np.clip((value - 50) / 5, -5, 5))


def advice(value: float | None) -> str:
    if value is None:
        return "Not enough data to judge the market mood."
    z = zone(value)
    return {
        "Extreme Fear": "Markets are very fearful. Long setups fail more often; keep size small, prefer PE/bearish setups "
                        "or wait for a clear reversal. Contrarian bounces can be sharp.",
        "Fear": "Cautious market. Favour bearish setups and only the strongest (grade A) bullish ones.",
        "Neutral": "Balanced market. Trade setups on their own merit in both directions.",
        "Greed": "Bullish market. Bullish setups have the wind behind them; be selective with PE/short trades.",
        "Extreme Greed": "Euphoric market. Trend is up but stretched; take profits faster and avoid chasing gaps.",
    }[z]
