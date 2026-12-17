"""Trend indicators: ADX (Wilder and the original variant), Aroon and the Choppiness Index."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import col, highest, lowest, rma, true_range, windows

__all__ = ["adx", "aroon", "choppiness"]


def adx(df: pd.DataFrame, n: int = 14, legacy: bool = False) -> pd.DataFrame:
    """Average Directional Index with +DI and -DI. Columns ``plus_di, minus_di, adx``.

    Default: J. Welles Wilder's definition. ``up = H - H[-1]``, ``down = L[-1] - L``; +DM is ``up`` when it is
    positive and larger than ``down`` (else 0), -DM the mirror; TR, +DM and -DM are smoothed with Wilder's RMA;
    ``DI = 100 * RMA(DM) / RMA(TR)``, ``DX = 100 * |+DI - -DI| / (+DI + -DI)`` and ``ADX = RMA(DX)``.

    ``legacy=True`` reproduces the original scripts: ``-DM = L.diff()`` clipped at 0 (a sign-flipped down move, then
    made positive by ``abs``), no "larger move wins" rule, ATR as an SMA of TR mixed with ``ewm(alpha=1/n)``
    (``adjust=True``) smoothing of the DMs, and a final ``((DX[-1] * (n - 1)) + DX) / n`` step smoothed again.
    """
    h, low = col(df, "high"), col(df, "low")
    tr = true_range(df)
    if legacy:
        plus_dm = h.diff().clip(lower=0)
        minus_dm = low.diff().clip(upper=0)
        atr = tr.rolling(n).mean()
        plus_di = 100 * (plus_dm.ewm(alpha=1 / n).mean() / atr)
        minus_di = (100 * (minus_dm.ewm(alpha=1 / n).mean() / atr)).abs()
        dx = ((plus_di - minus_di).abs() / (plus_di + minus_di).abs()) * 100
        raw = ((dx.shift(1) * (n - 1)) + dx) / n
        smooth = raw.ewm(alpha=1 / n).mean()
        return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": smooth})
    up = h.diff()
    down = -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index).where(up.notna())
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index).where(down.notna())
    atr = rma(tr.where(up.notna()), n, min_periods=n)
    plus_di = 100 * rma(plus_dm, n, min_periods=n) / atr
    minus_di = 100 * rma(minus_dm, n, min_periods=n) / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": rma(dx, n, min_periods=n)})


def _bars_since_extreme(values: np.ndarray, n: int, highest_value: bool) -> np.ndarray:
    """For each bar, bars since the highest (or lowest) value of the last ``n + 1`` bars; ties go to the newest."""
    out = np.full(len(values), np.nan)
    if len(values) <= n:
        return out
    w = windows(values, n + 1)[:, ::-1]  # newest first
    pos = np.argmax(w, axis=1) if highest_value else np.argmin(w, axis=1)
    out[n:] = np.where(np.isnan(w).any(axis=1), np.nan, pos)
    return out


def aroon(df: pd.DataFrame, n: int = 25) -> pd.DataFrame:
    """Aroon Up/Down: ``100 * (n - bars since the n-period high (low)) / n`` over the last ``n + 1`` bars.

    Computed locally (the original fetched it from Twelve Data); ties pick the most recent bar, as TA-Lib does.
    """
    up = 100.0 * (n - _bars_since_extreme(col(df, "high").to_numpy(), n, True)) / n
    down = 100.0 * (n - _bars_since_extreme(col(df, "low").to_numpy(), n, False)) / n
    return pd.DataFrame({"aroon_up": up, "aroon_down": down}, index=df.index)


def choppiness(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """Choppiness Index: ``100 * log10(sum_n(TR) / (HH_n - LL_n)) / log10(n)``. Below 38.2 reads as trending."""
    tr_sum = true_range(df).rolling(n, min_periods=n).sum()
    span = highest(col(df, "high"), n) - lowest(col(df, "low"), n)
    return (100.0 * np.log10(tr_sum / span) / np.log10(n)).rename("chop")

