"""Overlap studies (drawn on the price chart): SMA, EMA, WMA and SuperTrend."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import col, ema, rma, sma, true_range, wma

__all__ = ["ema", "rma", "sma", "supertrend", "wma"]


def supertrend(df: pd.DataFrame, n: int = 10, multiplier: float = 3.0, legacy: bool = False) -> pd.DataFrame:
    """SuperTrend (10, 3).

    Basic bands are ``(H + L) / 2 +/- multiplier * ATR``. The final upper band only moves down (it takes the basic
    upper band when that is lower, or when the previous close broke above the previous final upper band); the final
    lower band only moves up, by the mirror rule. The SuperTrend line is the final upper band in a downtrend and the
    final lower band in an uptrend, switching when the close crosses the active band.

    ATR: Wilder's ATR over ``n`` bars by default. ``legacy=True`` uses the original ``TR.ewm(10).mean()``, which is
    ``ewm(com=10, adjust=True)`` (a much slower average than its name suggests), and starts both final bands at 0
    as the original did.

    The recursion runs on NumPy arrays (the original filled empty DataFrames cell by cell). Returns columns
    ``supertrend``, ``final_upper``, ``final_lower`` and ``direction`` (+1 uptrend, -1 downtrend).
    """
    h, low, c = col(df, "high"), col(df, "low"), col(df, "close")
    tr = true_range(df)
    atr = tr.ewm(com=n).mean() if legacy else rma(tr, n, min_periods=n)
    hl2 = ((h + low) / 2.0).to_numpy()
    basic_upper = hl2 + multiplier * atr.to_numpy()
    basic_lower = hl2 - multiplier * atr.to_numpy()
    close = c.to_numpy()
    size = len(close)
    fu = np.full(size, np.nan)
    fl = np.full(size, np.nan)
    st = np.full(size, np.nan)
    direction = np.full(size, np.nan)
    valid = np.flatnonzero(~np.isnan(basic_upper))
    if len(valid):
        i0 = int(valid[0])
        fu[i0] = 0.0 if legacy else basic_upper[i0]
        fl[i0] = 0.0 if legacy else basic_lower[i0]
        direction[i0] = -1.0 if legacy or close[i0] <= fu[i0] else 1.0
        st[i0] = fu[i0] if direction[i0] < 0 else fl[i0]
        for i in range(i0 + 1, size):
            fu[i] = basic_upper[i] if (basic_upper[i] < fu[i - 1] or close[i - 1] > fu[i - 1]) else fu[i - 1]
            fl[i] = basic_lower[i] if (basic_lower[i] > fl[i - 1] or close[i - 1] < fl[i - 1]) else fl[i - 1]
            if direction[i - 1] < 0:
                direction[i] = 1.0 if close[i] > fu[i] else -1.0
            else:
                direction[i] = -1.0 if close[i] < fl[i] else 1.0
            st[i] = fl[i] if direction[i] > 0 else fu[i]
        if legacy:  # the original dropped its first row (bands initialised to 0)
            st[i0] = fu[i0] = fl[i0] = direction[i0] = np.nan
    return pd.DataFrame({"supertrend": st, "final_upper": fu, "final_lower": fl, "direction": direction},
                        index=df.index)
