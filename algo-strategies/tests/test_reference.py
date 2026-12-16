"""Indicators against pandas-ta and TA-Lib where the definitions match (skipped when those libraries are absent).

Recursive averages are seeded differently (TA-Lib and pandas-ta often start from an SMA), so those comparisons use
the last bars, after the seed has decayed to nothing.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algo_strategies import indicators as ind

TAIL = 200


def close_tail(a, b, rtol: float = 1e-7, tail: int = TAIL) -> None:
    np.testing.assert_allclose(np.asarray(a, float)[-tail:], np.asarray(b, float)[-tail:], rtol=rtol, atol=1e-9)


def pick(df: pd.DataFrame, prefix: str) -> pd.Series:
    cols = [c for c in df.columns if str(c).startswith(prefix)]
    assert len(cols) == 1, (prefix, list(df.columns))
    return df[cols[0]]


# ---- TA-Lib -------------------------------------------------------------------------------------------------
@pytest.fixture
def talib():
    return pytest.importorskip("talib")


def test_talib_moving_averages(ohlcv, talib):
    c = ohlcv["close"]
    close_tail(ind.sma(c, 20), talib.SMA(c, 20), tail=len(c) - 19)
    close_tail(ind.wma(c, 10), talib.WMA(c, 10), tail=len(c) - 9)
    close_tail(ind.ema(c, 20), talib.EMA(c, 20))
    close_tail(ind.roc(c, 14), talib.ROC(c, 14), tail=len(c) - 14)


def test_talib_rsi_macd(ohlcv, talib):
    c = ohlcv["close"]
    close_tail(ind.rsi(c, 14), talib.RSI(c, 14))
    line, sig, hist = talib.MACD(c, 12, 26, 9)
    m = ind.macd(c)
    close_tail(m["macd"], line)
    close_tail(m["signal"], sig)
    close_tail(m["hist"], hist)


def test_talib_bbands_population_std(ohlcv, talib):
    upper, middle, lower = talib.BBANDS(ohlcv["close"], 20, 2, 2, 0)
    bb = ind.bollinger(ohlcv["close"], 20, 2, ddof=0)
    n = len(ohlcv) - 19
    close_tail(bb["upper"], upper, tail=n)
    close_tail(bb["middle"], middle, tail=n)
    close_tail(bb["lower"], lower, tail=n)


def test_talib_oscillators(ohlcv, talib):
    h, low, c = ohlcv["high"], ohlcv["low"], ohlcv["close"]
    close_tail(ind.cci(ohlcv, 20), talib.CCI(h, low, c, 20), tail=len(c) - 19)
    close_tail(ind.williams_r(ohlcv, 14), talib.WILLR(h, low, c, 14), tail=len(c) - 13)
    k, d = talib.STOCH(h, low, c, fastk_period=14, slowk_period=3, slowk_matype=0, slowd_period=3, slowd_matype=0)
    st = ind.stoch(ohlcv, 14, 3, 3)
    close_tail(st["k"], k, tail=len(c) - 17)
    close_tail(st["d"], d, tail=len(c) - 19)


def test_talib_aroon_atr_adx(ohlcv, talib):
    h, low, c = ohlcv["high"], ohlcv["low"], ohlcv["close"]
    down, up = talib.AROON(h, low, 25)
    a = ind.aroon(ohlcv, 25)
    close_tail(a["aroon_up"], up, tail=len(c) - 25)
    close_tail(a["aroon_down"], down, tail=len(c) - 25)
    close_tail(ind.atr(ohlcv, 14), talib.ATR(h, low, c, 14))
    x = ind.adx(ohlcv, 14)
    close_tail(x["plus_di"], talib.PLUS_DI(h, low, c, 14))
    close_tail(x["minus_di"], talib.MINUS_DI(h, low, c, 14))
    close_tail(x["adx"], talib.ADX(h, low, c, 14))


# ---- pandas-ta ----------------------------------------------------------------------------------------------
@pytest.fixture
def ta():
    return pytest.importorskip("pandas_ta")


def test_pandas_ta_awesome_coppock_kst(ohlcv, ta):
    h, low, c = ohlcv["high"], ohlcv["low"], ohlcv["close"]
    close_tail(ind.ao(ohlcv), ta.ao(h, low, fast=5, slow=34), tail=len(c) - 33)
    close_tail(ind.coppock(c), ta.coppock(c, length=10, fast=11, slow=14), tail=len(c) - 23)
    k = ta.kst(c)
    out = ind.kst(c)  # pandas-ta's KST is 100x larger (its ROCs carry an extra factor of 100); the shape is identical
    close_tail(out["kst"] * 100, pick(k, "KST_"))
    close_tail(out["signal"] * 100, pick(k, "KSTs"))


def test_pandas_ta_rvgi_tsi_chop(ohlcv, ta):
    o, h, low, c = ohlcv["open"], ohlcv["high"], ohlcv["low"], ohlcv["close"]
    r = ta.rvgi(o, h, low, c, length=10, swma_length=4)
    out = ind.rvi(ohlcv, 10)
    close_tail(out["rvi"], pick(r, "RVGI_"))
    close_tail(out["signal"], pick(r, "RVGIs"))
    t = ta.tsi(c, fast=13, slow=25, signal=12)
    out = ind.tsi(c)
    close_tail(out["tsi"], pick(t, "TSI_"))
    close_tail(out["signal"], pick(t, "TSIs"))
    close_tail(ind.choppiness(ohlcv, 14), ta.chop(h, low, c, length=14, atr_length=1), tail=len(c) - 14)
