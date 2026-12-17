"""Building blocks shared by every indicator module. All functions are pure and vectorized."""

from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view


def col(df: pd.DataFrame, name: str) -> pd.Series:
    """Column ``name`` as float, with a clear error when it is missing."""
    if name not in df.columns:
        raise KeyError(f"Indicator needs a '{name}' column (have: {', '.join(map(str, df.columns))})")
    return df[name].astype(float)


def windows(values: np.ndarray, n: int) -> np.ndarray:
    """Read-only (len - n + 1, n) view of every ``n``-bar window, oldest bar first."""
    return sliding_window_view(values, n)


def sma(series: pd.Series, n: int) -> pd.Series:
    """Simple moving average over ``n`` bars (NaN until ``n`` bars exist)."""
    return series.rolling(n, min_periods=n).mean()


def ema(series: pd.Series, n: int, adjust: bool = False, min_periods: int = 0) -> pd.Series:
    """Exponential moving average with ``span = n`` (alpha = 2 / (n + 1)), ``adjust=False`` like the originals."""
    return series.ewm(span=n, adjust=adjust, min_periods=min_periods).mean()


def rma(series: pd.Series, n: int, min_periods: int = 0) -> pd.Series:
    """Wilder's smoothing (RMA / SMMA): ``ewm(alpha=1/n, adjust=False)``."""
    return series.ewm(alpha=1.0 / n, adjust=False, min_periods=min_periods).mean()


def wma(series: pd.Series, n: int) -> pd.Series:
    """Linearly weighted moving average: weights 1..n, the newest bar weighted n."""
    values = series.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    if len(values) >= n:
        w = np.arange(1, n + 1, dtype=float)
        out[n - 1:] = windows(values, n) @ w / w.sum()
    return pd.Series(out, index=series.index, name=series.name)


def roc(series: pd.Series, n: int) -> pd.Series:
    """Rate of change in percent: ``100 * (C - C[n bars ago]) / C[n bars ago]``."""
    prev = series.shift(n)
    return 100.0 * (series - prev) / prev


def highest(series: pd.Series, n: int) -> pd.Series:
    """Rolling ``n``-bar maximum."""
    return series.rolling(n, min_periods=n).max()


def lowest(series: pd.Series, n: int) -> pd.Series:
    """Rolling ``n``-bar minimum."""
    return series.rolling(n, min_periods=n).min()


def true_range(df: pd.DataFrame) -> pd.Series:
    """``max(H - L, |H - C[-1]|, |L - C[-1]|)``; the first bar, with no previous close, is ``H - L``."""
    h, low, c = col(df, "high"), col(df, "low"), col(df, "close")
    pc = c.shift(1)
    tr = pd.concat([h - low, (h - pc).abs(), (low - pc).abs()], axis=1).max(axis=1)
    return tr.rename("tr")
