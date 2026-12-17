"""Volatility indicators: true range, ATR, Bollinger Bands and Keltner Channel."""

from __future__ import annotations

import pandas as pd

from .core import col, ema, rma, sma, true_range

__all__ = ["atr", "bollinger", "keltner", "true_range"]


def atr(df: pd.DataFrame, n: int = 14, method: str = "wilder") -> pd.Series:
    """Average true range. ``method``: ``"wilder"`` (RMA, the standard), ``"sma"`` or ``"ema"`` (span ``n``)."""
    tr = true_range(df)
    if method == "wilder":
        out = rma(tr, n, min_periods=n)
    elif method == "sma":
        out = sma(tr, n)
    elif method == "ema":
        out = ema(tr, n, min_periods=n)
    else:
        raise ValueError(f"Unknown ATR method {method!r}")
    return out.rename("atr")


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0, ddof: int = 1) -> pd.DataFrame:
    """Bollinger Bands: ``middle = SMA_n``, ``upper/lower = middle +/- k * std_n``.

    ``ddof=1`` (sample standard deviation) matches pandas' default and the original scripts; TA-Lib uses ``ddof=0``.
    Columns are ``lower, middle, upper`` (in that order, to avoid the original's unpacking mix-up).
    """
    middle = sma(close, n)
    std = close.rolling(n, min_periods=n).std(ddof=ddof)
    return pd.DataFrame({"lower": middle - k * std, "middle": middle, "upper": middle + k * std})


def keltner(df: pd.DataFrame, n: int = 20, k: float = 2.0, atr_n: int = 10, legacy: bool = False) -> pd.DataFrame:
    """Keltner Channel: ``middle +/- k * ATR``.

    Default (standard): ``middle = EMA_n`` (``span = n``) and Wilder's ATR over ``atr_n`` bars.
    ``legacy=True`` reproduces the original: ``close.ewm(20).mean()``, which pandas reads as ``com = 20`` (about a
    41-bar EMA, not 20), and ``TR.ewm(alpha=1/atr_n).mean()``, both with pandas' default ``adjust=True``.
    """
    c, tr = col(df, "close"), true_range(df)
    if legacy:
        middle = c.ewm(com=n).mean()
        band = tr.ewm(alpha=1.0 / atr_n).mean()
    else:
        middle = ema(c, n)
        band = rma(tr, atr_n, min_periods=atr_n)
    return pd.DataFrame({"lower": middle - k * band, "middle": middle, "upper": middle + k * band})
