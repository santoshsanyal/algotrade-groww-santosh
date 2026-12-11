"""Daily-chart analysis engine for shares and F&O underlyings.

Everything here is a pure function of daily OHLCV candles (oldest first) so it can be
unit-tested and backtested on history. Nothing here predicts with certainty: the score is a
weighted summary of well-known technical evidence, and its historical hit-rate is measured in
backtest_daily.py.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import indicators as ind


# ---- extra indicators -------------------------------------------------------
def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus = np.where((up > dn) & (up > 0), up, 0.0)
    minus = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = ind.atr(df, 1)  # true range smoothed with alpha=1 -> raw TR
    atr_n = tr.ewm(alpha=1 / n, adjust=False).mean()
    pdi = 100 * pd.Series(plus, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / atr_n
    mdi = 100 * pd.Series(minus, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / atr_n
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def macd_hist(close: pd.Series) -> pd.Series:
    m = ind.ema(close, 12) - ind.ema(close, 26)
    return m - ind.ema(m, 9)


def bb_width(close: pd.Series, n: int = 20) -> pd.Series:
    ma, sd = close.rolling(n).mean(), close.rolling(n).std()
    return 4 * sd / ma


def obv(df: pd.DataFrame) -> pd.Series:
    sign = np.sign(df["close"].diff().fillna(0))
    return (sign * df["volume"].fillna(0)).cumsum()


def stochastic(df: pd.DataFrame, n: int = 14, d: int = 3) -> tuple[pd.Series, pd.Series]:
    ll, hh = df["low"].rolling(n).min(), df["high"].rolling(n).max()
    k = 100 * (df["close"] - ll) / (hh - ll).replace(0, np.nan)
    k = k.rolling(d).mean()
    return k, k.rolling(d).mean()


def percent_b(close: pd.Series, n: int = 20) -> pd.Series:
    ma, sd = close.rolling(n).mean(), close.rolling(n).std()
    return (close - (ma - 2 * sd)) / (4 * sd).replace(0, np.nan)


def mfi(df: pd.DataFrame, n: int = 14) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    flow = tp * df["volume"].fillna(0)
    up = flow.where(tp > tp.shift(), 0.0).rolling(n).sum()
    dn = flow.where(tp < tp.shift(), 0.0).rolling(n).sum()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def cmf(df: pd.DataFrame, n: int = 20) -> pd.Series:
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    mfm = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / rng
    v = df["volume"].fillna(0)
    return (mfm * v).rolling(n).sum() / v.rolling(n).sum().replace(0, np.nan)


def rolling_vwap(df: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    v = df["volume"].fillna(0)
    return (tp * v).rolling(n).sum() / v.rolling(n).sum().replace(0, np.nan)


def weekly(df: pd.DataFrame) -> pd.DataFrame:
    w = df.set_index(pd.to_datetime(df["time"])).resample("W-FRI").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    return w.reset_index()


# ---- support / resistance ---------------------------------------------------
def swing_levels(df: pd.DataFrame, k: int = 3, lookback: int = 120) -> tuple[list[float], list[float]]:
    """Fractal swing highs/lows (highest/lowest within k bars each side) over the lookback."""
    d = df.tail(lookback).reset_index(drop=True)
    win = 2 * k + 1
    hmax = d["high"].rolling(win, center=True).max()
    lmin = d["low"].rolling(win, center=True).min()
    highs = d.loc[(d["high"] == hmax), "high"].astype(float).tolist()
    lows = d.loc[(d["low"] == lmin), "low"].astype(float).tolist()
    return highs, lows


def cluster(levels: list[float], tol: float) -> list[tuple[float, int]]:
    """Merge levels closer than tol; returns (level, touches) sorted by level."""
    out: list[list[float]] = []
    for x in sorted(levels):
        if out and x - out[-1][-1] <= tol:
            out[-1].append(x)
        else:
            out.append([x])
    return [(float(np.mean(g)), len(g)) for g in out]


def support_resistance(df: pd.DataFrame, atr_v: float) -> dict:
    highs, lows = swing_levels(df)
    lv = cluster(highs + lows, tol=max(atr_v * 0.5, 1e-9))
    c = float(df["close"].iloc[-1])
    above = [(x, n) for x, n in lv if x > c]
    below = [(x, n) for x, n in lv if x < c]
    res = min(above, key=lambda t: t[0]) if above else None
    sup = max(below, key=lambda t: t[0]) if below else None
    return {
        "resistance": res[0] if res else None, "resistance_touches": res[1] if res else 0,
        "support": sup[0] if sup else None, "support_touches": sup[1] if sup else 0,
    }


# ---- candlestick / chart patterns --------------------------------------------
def candle_patterns(df: pd.DataFrame) -> list[str]:
    if len(df) < 8:
        return []
    o, h, l, c = (df[k].astype(float).to_numpy() for k in ("open", "high", "low", "close"))
    # patterns built on the open need the real one, not clean_ohlc's estimate (Groww often leaves it blank)
    est = df["open_est"].fillna(False).astype(bool).to_numpy() if "open_est" in df else [False] * len(df)
    pats = []
    body, rng = abs(c[-1] - o[-1]), max(h[-1] - l[-1], 1e-9)
    upper, lower = h[-1] - max(o[-1], c[-1]), min(o[-1], c[-1]) - l[-1]
    if not (est[-1] or est[-2]):
        if c[-1] > o[-1] and c[-2] < o[-2] and c[-1] >= o[-2] and o[-1] <= c[-2]:
            pats.append("bullish engulfing")
        if c[-1] < o[-1] and c[-2] > o[-2] and c[-1] <= o[-2] and o[-1] >= c[-2]:
            pats.append("bearish engulfing")
    if not est[-1]:
        if lower >= 2 * body and upper <= body and body / rng < 0.4:
            pats.append("hammer")
        if upper >= 2 * body and lower <= body and body / rng < 0.4:
            pats.append("shooting star")
        if body / rng < 0.1:
            pats.append("doji")
    if h[-1] <= h[-2] and l[-1] >= l[-2]:
        pats.append("inside day")
    if (h[-7:] - l[-7:]).argmin() == 6:
        pats.append("NR7")
    if l[-1] > h[-2]:
        pats.append("gap up")
    if h[-1] < l[-2]:
        pats.append("gap down")
    return pats


# ---- main analysis ---------------------------------------------------------
def grade_for(score: float) -> str:
    """A (strong) / B / C / - (no edge), from the size of the signed score."""
    s = abs(score or 0)
    return "A" if s >= 60 else "B" if s >= 45 else "C" if s >= 35 else "-"


def analyse(df: pd.DataFrame, bench: pd.DataFrame | None = None) -> dict | None:
    """Full analysis of one symbol. Returns None if there is too little history."""
    from .candles import clean_ohlc

    df = clean_ohlc(df.copy())
    if len(df) < 60:
        return None
    if "volume" not in df:
        df["volume"] = np.nan
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
    close = df["close"].astype(float)
    c = float(close.iloc[-1])
    a = float(ind.atr(df, 14).iloc[-1])
    e20, e50 = ind.ema(close, 20), ind.ema(close, 50)
    e200 = ind.ema(close, 200) if len(df) >= 200 else ind.ema(close, 100)
    adx_v = float(adx(df).iloc[-1])
    rsi_v = float(ind.rsi(close).iloc[-1])
    mh = macd_hist(close)
    bbw = bb_width(close)
    bbw_pct = float((bbw.tail(120) <= bbw.iloc[-1]).mean() * 100) if bbw.notna().sum() > 30 else None
    vol = df["volume"]
    avg_vol20 = float(vol.tail(21).iloc[:-1].mean()) if vol.notna().any() else math.nan
    vol_ratio = float(vol.iloc[-1] / avg_vol20) if avg_vol20 and not math.isnan(avg_vol20) else None
    turnover_cr = float((close * vol).tail(20).mean() / 1e7) if vol.notna().any() else None
    ch = close.diff().tail(20)
    v20 = vol.tail(20)
    up_v, dn_v = float(v20[ch > 0].sum()), float(v20[ch < 0].sum())
    accum = up_v / dn_v if dn_v > 0 else None
    obv_s = obv(df)
    obv_up = bool(obv_s.iloc[-1] > obv_s.tail(20).mean())
    hi_n, lo_n = float(df["high"].tail(250).max()), float(df["low"].tail(250).min())
    hi20, lo20 = float(df["high"].tail(21).iloc[:-1].max()), float(df["low"].tail(21).iloc[:-1].min())

    w = weekly(df)
    wk_trend = "SIDEWAYS"
    if len(w) >= 12:
        we10, we20 = ind.ema(w["close"], 10).iloc[-1], ind.ema(w["close"], 20 if len(w) >= 25 else 10).iloc[-1]
        wc = w["close"].iloc[-1]
        wk_trend = "UP" if wc > we10 >= we20 * 0.995 else "DOWN" if wc < we10 <= we20 * 1.005 else "SIDEWAYS"
    d_trend = "UP" if c > e20.iloc[-1] > e50.iloc[-1] else "DOWN" if c < e20.iloc[-1] < e50.iloc[-1] else "SIDEWAYS"

    def ret(n):
        return float(close.iloc[-1] / close.iloc[-1 - n] - 1) * 100 if len(close) > n else None

    rs20 = rs60 = None
    if bench is not None and len(bench) > 61:
        b = bench["close"].astype(float)
        r20, r60 = ret(20), ret(60)
        rs20 = r20 - float(b.iloc[-1] / b.iloc[-21] - 1) * 100 if r20 is not None else None
        rs60 = r60 - float(b.iloc[-1] / b.iloc[-61] - 1) * 100 if r60 is not None else None

    st_df = ind.supertrend(df, 10, 3.0)
    st_trend = int(st_df["trend"].iloc[-1])
    st_flip = bool(st_df["trend"].iloc[-1] != st_df["trend"].iloc[-2])
    k, dline = stochastic(df)
    stoch_k, stoch_d = float(k.iloc[-1]), float(dline.iloc[-1])
    stoch_cross_up = bool(k.iloc[-2] < dline.iloc[-2] and k.iloc[-1] > dline.iloc[-1])
    stoch_cross_dn = bool(k.iloc[-2] > dline.iloc[-2] and k.iloc[-1] < dline.iloc[-1])
    pb = float(percent_b(close).iloc[-1])
    don_hi = float(df["high"].iloc[-21:-1].max())
    don_lo = float(df["low"].iloc[-21:-1].min())
    has_vol = vol.notna().sum() > 30 and vol.fillna(0).sum() > 0
    mfi_v = float(mfi(df).iloc[-1]) if has_vol else None
    cmf_v = float(cmf(df).iloc[-1]) if has_vol else None
    vwap20 = float(rolling_vwap(df).iloc[-1]) if has_vol else None
    sr = support_resistance(df, a)
    pats = candle_patterns(df)
    last, prev = df.iloc[-1], df.iloc[-2]

    # ---- combined score (-100..+100) with reasons --------------------------
    score, reasons = 0.0, []

    def add(pts, why):
        nonlocal score
        score += pts
        reasons.append(("+" if pts > 0 else "−") + " " + why)

    if d_trend == "UP":
        add(15, "rising trend: price is above its 20-day and 50-day averages")
    elif d_trend == "DOWN":
        add(-15, "falling trend: price is below its 20-day and 50-day averages")
    if wk_trend == "UP":
        add(10, "the bigger weekly trend is also up")
    elif wk_trend == "DOWN":
        add(-10, "the bigger weekly trend is also down")
    if c > e200.iloc[-1]:
        add(5, "trading above its long-term (200-day) average")
    else:
        add(-5, "trading below its long-term (200-day) average")
    if adx_v >= 25:
        add(5 if d_trend == "UP" else -5 if d_trend == "DOWN" else 0.0001, f"the trend is strong, not choppy (ADX {adx_v:.0f})")
    if mh.iloc[-1] > 0 and mh.iloc[-1] > mh.iloc[-2]:
        add(5, "momentum is picking up (MACD)")
    elif mh.iloc[-1] < 0 and mh.iloc[-1] < mh.iloc[-2]:
        add(-5, "momentum is fading (MACD)")
    if rsi_v >= 75:
        add(-5, f"rose too far too fast (RSI {rsi_v:.0f}): a pullback is possible")
    elif rsi_v <= 25:
        add(5, f"fell too far too fast (RSI {rsi_v:.0f}): a bounce is possible")
    elif 55 <= rsi_v < 75:
        add(5, f"healthy buying momentum (RSI {rsi_v:.0f})")
    elif 25 < rsi_v <= 45:
        add(-5, f"weak momentum (RSI {rsi_v:.0f})")
    if rs20 is not None:
        if rs20 > 3 and (rs60 or 0) > 0:
            add(10, f"doing better than NIFTY ({rs20:+.1f}% vs the index over 20 days)")
        elif rs20 < -3 and (rs60 or 0) < 0:
            add(-10, f"doing worse than NIFTY ({rs20:+.1f}% vs the index over 20 days)")
    if st_trend == 1:
        add(5, "Supertrend indicator says up" + (" (just turned up)" if st_flip else ""))
    else:
        add(-5, "Supertrend indicator says down" + (" (just turned down)" if st_flip else ""))
    if stoch_cross_up and stoch_k < 30:
        add(4, f"Stochastic turned up from oversold ({stoch_k:.0f})")
    elif stoch_cross_dn and stoch_k > 70:
        add(-4, f"Stochastic turned down from overbought ({stoch_k:.0f})")
    if c > don_hi:
        add(5, "broke above its highest price of the last 20 days")
    elif c < don_lo:
        add(-5, "broke below its lowest price of the last 20 days")
    if pb > 1:
        reasons.append(f"• closed above the upper Bollinger band (%B {pb:.2f}): strong but stretched")
    elif pb < 0:
        reasons.append(f"• closed below the lower Bollinger band (%B {pb:.2f}): weak but stretched")
    if cmf_v is not None:
        if cmf_v > 0.1:
            add(4, f"money flowing in (Chaikin Money Flow {cmf_v:+.2f})")
        elif cmf_v < -0.1:
            add(-4, f"money flowing out (Chaikin Money Flow {cmf_v:+.2f})")
    if mfi_v is not None:
        if mfi_v >= 80:
            add(-3, f"Money Flow Index overbought ({mfi_v:.0f})")
        elif mfi_v <= 20:
            add(3, f"Money Flow Index oversold ({mfi_v:.0f})")
    if vwap20 is not None:
        add(3 if c > vwap20 else -3, f"price {'above' if c > vwap20 else 'below'} its 20-day VWAP ({vwap20:,.2f})")
    if accum is not None:
        if accum > 1.3 and obv_up:
            add(10, "buyers are in control: more shares trade on up days than down days")
        elif accum < 0.77 and not obv_up:
            add(-10, "sellers are in control: more shares trade on down days than up days")
    if vol_ratio and vol_ratio > 1.5:
        add(5 if c > float(prev["close"]) else -5, f"traded {vol_ratio:.1f}x its usual volume today")
    if c >= 0.97 * hi_n:
        add(10, "close to its 52-week high: few past buyers waiting to sell")
    if c <= 1.03 * lo_n:
        add(-10, "close to its 52-week low")
    for p in pats:
        pts = {"bullish engulfing": 5, "hammer": 3, "gap up": 3, "bearish engulfing": -5, "shooting star": -3,
               "gap down": -3}.get(p)
        if pts:
            add(pts, f"{p} candle")
    squeeze = (bbw_pct is not None and bbw_pct <= 15) or "NR7" in pats or "inside day" in pats
    if squeeze:
        reasons.append("• price has been moving in a tight range: a bigger move often follows")
    score = max(-100.0, min(100.0, score))

    # ---- setups for the next session ---------------------------------------
    buf = 0.1 * a
    long_entry = float(last["high"]) + buf
    long_stop = max(float(last["low"]), long_entry - a)
    short_entry = float(last["low"]) - buf
    short_stop = min(float(last["high"]), short_entry + a)
    if sr["resistance"] and sr["resistance"] - c < 0.5 * a and sr["resistance"] > long_entry - buf:
        long_entry = sr["resistance"] + buf      # breakout must clear nearby resistance
        long_stop = max(long_stop, long_entry - a)
    setup = "NONE"
    if score >= 35:
        setup = "LONG"
    elif score <= -35:
        setup = "SHORT"
    elif squeeze and abs(score) < 35:
        setup = "BOTH"
    grade = grade_for(score)

    return {
        "close": c, "change_pct": (c / float(prev["close"]) - 1) * 100, "atr": a, "atr_pct": a / c * 100,
        "trend_daily": d_trend, "trend_weekly": wk_trend, "adx": adx_v, "rsi": rsi_v,
        "macd_hist": float(mh.iloc[-1]), "bb_width_pct": bbw_pct, "squeeze": squeeze,
        "vol_ratio": vol_ratio, "turnover_cr": turnover_cr, "accum_ratio": accum,
        "rs20": rs20, "rs60": rs60, "high_52w": hi_n, "low_52w": lo_n, "high_20d": hi20, "low_20d": lo20,
        "ema20": float(e20.iloc[-1]), "ema50": float(e50.iloc[-1]), "ema_long": float(e200.iloc[-1]),
        "supertrend": "UP" if st_trend == 1 else "DOWN", "stoch_k": stoch_k, "stoch_d": stoch_d,
        "percent_b": pb, "donchian_high": don_hi, "donchian_low": don_lo,
        "mfi": mfi_v, "cmf": cmf_v, "vwap20": vwap20,
        **sr, "patterns": ", ".join(pats),
        "score": round(score, 1), "grade": grade, "setup": setup,
        "long_entry": round(long_entry, 2), "long_stop": round(long_stop, 2),
        "long_target": round(long_entry + 2 * (long_entry - long_stop), 2),
        "short_entry": round(short_entry, 2), "short_stop": round(short_stop, 2),
        "short_target": round(short_entry - 2 * (short_stop - short_entry), 2),
        "reasons": "\n".join(reasons),
    }
