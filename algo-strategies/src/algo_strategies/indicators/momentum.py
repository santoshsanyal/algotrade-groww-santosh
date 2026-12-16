"""Momentum indicators: AO, CCI, Coppock, Disparity, KST, MACD, RSI, RVI, Stochastic, TSI and Williams %R.

Everything is computed locally with pandas/NumPy (the original fetched CCI and the Stochastic from Alpha Vantage).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .core import col, ema, highest, lowest, roc, sma, windows, wma

__all__ = ["ao", "cci", "coppock", "disparity", "kst", "macd", "roc", "rsi", "rvi", "stoch", "tsi", "williams_r"]


def ao(df: pd.DataFrame, fast: int = 5, slow: int = 34, legacy: bool = False) -> pd.Series:
    """Awesome Oscillator: ``SMA_fast(median) - SMA_slow(median)``.

    Standard median price is ``(H + L) / 2``. ``legacy=True`` uses the original ``close.rolling(2).median()``
    (the average of the last two closes).
    """
    median = col(df, "close").rolling(2).median() if legacy else (col(df, "high") + col(df, "low")) / 2.0
    return (sma(median, fast) - sma(median, slow)).rename("ao")


def cci(df: pd.DataFrame, n: int = 20, constant: float = 0.015) -> pd.Series:
    """Commodity Channel Index: ``(TP - SMA_n(TP)) / (constant * mean absolute deviation_n(TP))``,
    ``TP = (H + L + C) / 3``. The mean absolute deviation is vectorized over sliding windows."""
    tp = (col(df, "high") + col(df, "low") + col(df, "close")) / 3.0
    values = tp.to_numpy()
    mad = np.full(len(values), np.nan)
    if len(values) >= n:
        w = windows(values, n)
        mad[n - 1:] = np.abs(w - w.mean(axis=1, keepdims=True)).mean(axis=1)
    return ((tp - sma(tp, n)) / (constant * pd.Series(mad, index=tp.index))).rename("cci")


def coppock(close: pd.Series, roc_long: int = 14, roc_short: int = 11, wma_n: int = 10) -> pd.Series:
    """Coppock Curve: ``WMA_wma_n(ROC_long + ROC_short)`` with linear weights 1..wma_n."""
    return wma(roc(close, roc_long) + roc(close, roc_short), wma_n).rename("coppock")


def disparity(close: pd.Series, n: int = 14) -> pd.Series:
    """Disparity Index: ``100 * (C - SMA_n) / SMA_n``."""
    m = sma(close, n)
    return (100.0 * (close - m) / m).rename("disparity")


def kst(close: pd.Series, rocs: tuple[int, int, int, int] = (10, 15, 20, 30),
        smas: tuple[int, int, int, int] = (10, 10, 10, 15), signal: int = 9) -> pd.DataFrame:
    """Know Sure Thing: ``sum(w_i * SMA_smas[i](ROC_rocs[i]))``, weights 1, 2, 3, 4; signal = ``SMA_signal(KST)``."""
    value = sum(w * sma(roc(close, r), s) for w, r, s in zip((1, 2, 3, 4), rocs, smas, strict=True))
    return pd.DataFrame({"kst": value, "signal": sma(value, signal)})


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    """MACD: ``EMA_fast - EMA_slow``; signal = ``EMA_signal(MACD)``; hist = MACD - signal (all ``adjust=False``)."""
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def rsi(close: pd.Series, n: int = 14, legacy: bool = False) -> pd.Series:
    """Wilder's RSI: average gains and losses smoothed with ``ewm(com=n-1, adjust=False)``,
    ``RSI = 100 - 100 / (1 + gain / loss)``.

    Default: NaN for the first ``n`` bars (warm-up). ``legacy=True`` matches the original, which kept every value
    except the first four rows (one from ``diff`` plus ``[3:]``).
    """
    delta = close.diff()
    min_periods = 0 if legacy else n
    gain = delta.clip(lower=0).ewm(com=n - 1, adjust=False, min_periods=min_periods).mean()
    loss = (-delta.clip(upper=0)).ewm(com=n - 1, adjust=False, min_periods=min_periods).mean()
    out = 100.0 - 100.0 / (1.0 + gain / loss)
    if legacy:
        out.iloc[:4] = np.nan
    return out.rename("rsi")


def _swma(x: pd.Series, lags: tuple[int, int, int, int]) -> pd.Series:
    """``x[-a] + 2 x[-b] + 2 x[-c] + x[-d]`` for lags (a, b, c, d)."""
    a, b, c, d = lags
    return x.shift(a) + 2 * x.shift(b) + 2 * x.shift(c) + x.shift(d)


def rvi(df: pd.DataFrame, n: int = 10, legacy: bool = False) -> pd.DataFrame:
    """Relative Vigor Index with signal line ``(RVI + 2 RVI[-1] + 2 RVI[-2] + RVI[-3]) / 6``.

    Default (Ehlers' standard, as in pandas-ta ``rvgi``): ``num = (C-O) + 2(C-O)[-1] + 2(C-O)[-2] + (C-O)[-3]``,
    ``den`` the same with ``H - L``, and ``RVI = sum_n(num) / sum_n(den)``.

    ``legacy=True`` reproduces the original: lags 0, 2, 3, 4 and ``RVI = SMA_n(sum_4(num) / sum_4(den))``.
    """
    co = col(df, "close") - col(df, "open")
    hl = col(df, "high") - col(df, "low")
    if legacy:
        num, den = _swma(co, (0, 2, 3, 4)), _swma(hl, (0, 2, 3, 4))
        value = sma(num.rolling(4).sum() / den.rolling(4).sum(), n)
    else:
        num, den = _swma(co, (0, 1, 2, 3)), _swma(hl, (0, 1, 2, 3))
        value = num.rolling(n, min_periods=n).sum() / den.rolling(n, min_periods=n).sum()
    return pd.DataFrame({"rvi": value, "signal": _swma(value, (0, 1, 2, 3)) / 6.0})


def stoch(df: pd.DataFrame, k: int = 14, smooth_k: int = 3, d: int = 3) -> pd.DataFrame:
    """Stochastic oscillator. Fast %K = ``100 * (C - LL_k) / (HH_k - LL_k)``; %K = ``SMA_smooth_k(fast %K)``
    (slow %K, as Alpha Vantage's STOCH with fastk 14 / slowk 3 / slowd 3); %D = ``SMA_d(%K)``.
    ``smooth_k=1`` gives the fast stochastic used by the advanced strategies."""
    c = col(df, "close")
    ll, hh = lowest(col(df, "low"), k), highest(col(df, "high"), k)
    fast_k = 100.0 * (c - ll) / (hh - ll)
    slow_k = sma(fast_k, smooth_k) if smooth_k > 1 else fast_k
    return pd.DataFrame({"k": slow_k, "d": sma(slow_k, d)})


def tsi(close: pd.Series, long: int = 25, short: int = 13, signal: int = 12) -> pd.DataFrame:
    """True Strength Index: ``100 * EMA_short(EMA_long(d)) / EMA_short(EMA_long(|d|))``, ``d = C.diff()``;
    signal = ``EMA_signal(TSI)``."""
    d = close.diff()
    value = 100.0 * ema(ema(d, long), short) / ema(ema(d.abs(), long), short)
    return pd.DataFrame({"tsi": value, "signal": ema(value, signal)})


def williams_r(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """Williams %R: ``-100 * (HH_n - C) / (HH_n - LL_n)`` (from 0 at the high to -100 at the low)."""
    hh, ll = highest(col(df, "high"), n), lowest(col(df, "low"), n)
    return (-100.0 * (hh - col(df, "close")) / (hh - ll)).rename("williams_r")
