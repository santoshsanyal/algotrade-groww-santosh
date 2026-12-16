"""Indicators against hand-computed values (tiny fixtures) and plain-loop reference implementations."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

import reference_impl as ref
from algo_strategies import indicators as ind

NAN = float("nan")


def same(actual, expected, rtol: float = 1e-10) -> None:
    np.testing.assert_allclose(np.asarray(actual, dtype=float), np.asarray(expected, dtype=float),
                               rtol=rtol, atol=1e-12, equal_nan=True)


def lists(df: pd.DataFrame) -> tuple[list, list, list, list]:
    return df["open"].tolist(), df["high"].tolist(), df["low"].tolist(), df["close"].tolist()


# ---- hand-computed ------------------------------------------------------------------------------------------
def test_sma_ema_wma_rma_roc_by_hand():
    s = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    same(ind.sma(s, 3), [NAN, NAN, 2, 3, 4])
    same(ind.ema(s[:4], 3), [1, 1.5, 2.25, 3.125])  # alpha = 0.5
    same(ind.rma(s[:4], 2), [1, 1.5, 2.25, 3.125])  # alpha = 1/2
    same(ind.wma(s[:4], 3), [NAN, NAN, 14 / 6, 20 / 6])
    same(ind.roc(pd.Series([100.0, 110.0, 99.0]), 1), [NAN, 10, -10])


def test_true_range_by_hand(tiny):
    same(ind.true_range(tiny), [2, 2, 3, 3, 3, 6])


def test_williams_r_and_stoch_by_hand(tiny):
    same(ind.williams_r(tiny, 3), [NAN, NAN, -25, -75, -80, -100 / 7])
    fast = ind.stoch(tiny, k=3, smooth_k=1, d=3)
    same(fast["k"], [NAN, NAN, 75, 25, 20, 600 / 7])
    same(fast["d"], [NAN, NAN, NAN, NAN, 40, (25 + 20 + 600 / 7) / 3])
    slow = ind.stoch(tiny, k=3, smooth_k=2, d=2)
    same(slow["k"], [NAN, NAN, NAN, 50, 22.5, (20 + 600 / 7) / 2])


def test_disparity_by_hand(tiny):
    same(ind.disparity(tiny["close"], 2), [NAN, 100 * 0.5 / 10.5, 100 * 0.5 / 11.5, 100 * -1 / 11, 100 * -0.5 / 9.5,
                                           100 * 2.5 / 11.5])


def test_awesome_oscillator_standard_and_legacy_by_hand(tiny):
    # standard: median = (H + L) / 2 = [10, 11, 11.5, 10.5, 9.5, 14]
    same(ind.ao(tiny, fast=2, slow=3), [NAN, NAN, 11.25 - 32.5 / 3, 11 - 11, 10 - 10.5, 11.75 - 34 / 3])
    # legacy: median = close.rolling(2).median() = [nan, 10.5, 11.5, 11, 9.5, 11.5]
    same(ind.ao(tiny, fast=2, slow=3, legacy=True), [NAN, NAN, NAN, 11.25 - 11, 10.25 - 32 / 3, 10.5 - 32 / 3])


def test_bollinger_by_hand():
    bb = ind.bollinger(pd.Series([1.0, 2.0, 3.0]), n=3, k=2)
    same(bb.iloc[2], [0, 2, 4])  # sample std of 1, 2, 3 is 1
    pop = ind.bollinger(pd.Series([1.0, 2.0, 3.0]), n=3, k=2, ddof=0)
    same(pop.iloc[2], [2 - 2 * math.sqrt(2 / 3), 2, 2 + 2 * math.sqrt(2 / 3)])


def test_cci_by_hand():
    flat = pd.DataFrame({"high": [1.0, 2.0, 3.0], "low": [1.0, 2.0, 3.0], "close": [1.0, 2.0, 3.0]})
    same(ind.cci(flat, 3), [NAN, NAN, (3 - 2) / (0.015 * 2 / 3)])  # = 100


def test_aroon_by_hand():
    df = pd.DataFrame({"high": [1.0, 5.0, 3.0, 2.0, 4.0], "low": [5.0, 1.0, 3.0, 4.0, 0.5]})
    a = ind.aroon(df, 4)
    same(a["aroon_up"], [NAN, NAN, NAN, NAN, 25])  # high 3 bars ago
    same(a["aroon_down"], [NAN, NAN, NAN, NAN, 100])  # low on this bar


def test_aroon_ties_pick_the_newest_bar():
    df = pd.DataFrame({"high": [5.0, 1.0, 5.0], "low": [1.0, 2.0, 1.0]})
    same(ind.aroon(df, 2)["aroon_up"], [NAN, NAN, 100])


def test_coppock_by_hand(tiny):
    c = tiny["close"].tolist()  # 10, 11, 12, 10, 9, 14
    s = [NAN, NAN] + [100 * (c[i] - c[i - 2]) / c[i - 2] + 100 * (c[i] - c[i - 1]) / c[i - 1] for i in range(2, 6)]
    expected = [NAN, NAN, NAN] + [(s[i - 1] + 2 * s[i]) / 3 for i in range(3, 6)]
    same(ind.coppock(tiny["close"], roc_long=2, roc_short=1, wma_n=2), expected)


def test_choppiness_by_hand(tiny):
    tr_sum = [NAN, 4, 5, 6, 6, 9]
    span = [NAN, 3, 3, 4, 4, 7]
    expected = [NAN] + [100 * math.log10(a / b) / math.log10(2) for a, b in zip(tr_sum[1:], span[1:], strict=True)]
    same(ind.choppiness(tiny, 2), expected)


def test_macd_hist_is_line_minus_signal(ohlcv):
    m = ind.macd(ohlcv["close"])
    same(m["hist"], m["macd"] - m["signal"])


# ---- plain-loop references ----------------------------------------------------------------------------------
def test_rsi_matches_loop(ohlcv):
    c = ohlcv["close"].tolist()
    same(ind.rsi(ohlcv["close"], 14), ref.rsi(c, 14))


def test_rsi_legacy_keeps_values_after_four_rows(ohlcv):
    out = ind.rsi(ohlcv["close"], 14, legacy=True)
    assert out.iloc[:4].isna().all() and out.iloc[4:].notna().all()


def test_macd_matches_loop(ohlcv):
    line, sig = ref.macd(ohlcv["close"].tolist())
    m = ind.macd(ohlcv["close"])
    same(m["macd"], line)
    same(m["signal"], sig)


def test_tsi_matches_loop(ohlcv):
    t, s = ref.tsi(ohlcv["close"].tolist(), 25, 13, 12)
    out = ind.tsi(ohlcv["close"])
    same(out["tsi"], t)
    same(out["signal"], s)


def test_kst_matches_loop(ohlcv):
    k, s = ref.kst(ohlcv["close"].tolist())
    out = ind.kst(ohlcv["close"])
    same(out["kst"], k)
    same(out["signal"], s)


def test_cci_matches_loop(ohlcv):
    _, h, low, c = lists(ohlcv)
    same(ind.cci(ohlcv, 20), ref.cci(h, low, c, 20))


@pytest.mark.parametrize("legacy", [False, True])
def test_rvi_matches_loop(ohlcv, legacy):
    o, h, low, c = lists(ohlcv)
    r, s = ref.rvi(o, h, low, c, 10, legacy=legacy)
    out = ind.rvi(ohlcv, 10, legacy=legacy)
    same(out["rvi"], r)
    same(out["signal"], s)


def test_adx_wilder_matches_loop(ohlcv):
    _, h, low, c = lists(ohlcv)
    p, m, a = ref.adx_wilder(h, low, c, 14)
    out = ind.adx(ohlcv, 14)
    same(out["plus_di"], p)
    same(out["minus_di"], m)
    same(out["adx"], a)


def test_adx_legacy_matches_original_formula(ohlcv):
    _, h, low, c = lists(ohlcv)
    n = 14
    pdm = [NAN] + [max(h[i] - h[i - 1], 0.0) for i in range(1, len(c))]
    mdm = [NAN] + [min(low[i] - low[i - 1], 0.0) for i in range(1, len(c))]
    atr = ref.sma(ref.true_range(h, low, c), n)
    p = [NAN if ref.isnan(t) else 100 * x / t for x, t in zip(ref.ewm(pdm, 1 / n, adjust=True), atr, strict=True)]
    m = [NAN if ref.isnan(t) else abs(100 * x / t) for x, t in zip(ref.ewm(mdm, 1 / n, adjust=True), atr, strict=True)]
    dx = [NAN if ref.isnan(a) else abs(a - b) / abs(a + b) * 100 for a, b in zip(p, m, strict=True)]
    raw = [NAN if ref.isnan(a) or ref.isnan(b) else (b * (n - 1) + a) / n
           for a, b in zip(dx, ref.shift(dx, 1), strict=True)]
    out = ind.adx(ohlcv, n, legacy=True)
    same(out["plus_di"], p)
    same(out["minus_di"], m)
    same(out["adx"], ref.ewm(raw, 1 / n, adjust=True))


def test_keltner_matches_loop_standard_and_legacy(ohlcv):
    _, h, low, c = lists(ohlcv)
    tr = ref.true_range(h, low, c)
    mid = ref.ema(c, 20)
    band = ref.ewm(tr, 1 / 10, min_periods=10)
    kc = ind.keltner(ohlcv, 20, 2.0, 10)
    same(kc["middle"], mid)
    same(kc["upper"], [a + 2 * b for a, b in zip(mid, band, strict=True)])
    mid_l = ref.ewm(c, 1 / 21, adjust=True)  # com = 20
    band_l = ref.ewm(tr, 1 / 10, adjust=True)
    kl = ind.keltner(ohlcv, 20, 2.0, 10, legacy=True)
    same(kl["middle"], mid_l)
    same(kl["lower"], [a - 2 * b for a, b in zip(mid_l, band_l, strict=True)])


def test_supertrend_legacy_matches_original_algorithm(ohlcv):
    _, h, low, c = lists(ohlcv)
    same(ind.supertrend(ohlcv, 10, 3.0, legacy=True)["supertrend"], ref.supertrend_original(h, low, c, 10, 3.0))


def test_supertrend_standard_invariants(ohlcv):
    st = ind.supertrend(ohlcv, 10, 3.0)
    ok = st.dropna()
    up = ok["direction"] > 0
    same(ok.loc[up, "supertrend"], ok.loc[up, "final_lower"])
    same(ok.loc[~up, "supertrend"], ok.loc[~up, "final_upper"])
    close = ohlcv["close"].reindex(ok.index)
    flips_up = (ok["direction"] > 0) & (ok["direction"].shift(1) < 0)
    flips_down = (ok["direction"] < 0) & (ok["direction"].shift(1) > 0)
    assert (close[flips_up] > ok.loc[flips_up, "final_upper"]).all()
    assert (close[flips_down] < ok.loc[flips_down, "final_lower"]).all()
    assert flips_up.sum() > 3 and flips_down.sum() > 3
    # the final upper band never rises unless the previous close broke above it
    prev_fu, prev_c = ok["final_upper"].shift(1), close.shift(1)
    rose = ok["final_upper"] > prev_fu
    assert (prev_c[rose] > prev_fu[rose]).all()
    assert st["supertrend"].iloc[:9].isna().all()  # ATR warm-up


def test_bollinger_band_order(ohlcv):
    bb = ind.bollinger(ohlcv["close"]).dropna()
    assert ((bb["lower"] < bb["middle"]) & (bb["middle"] < bb["upper"])).all()


@pytest.mark.parametrize("fn", [
    lambda d: ind.ao(d), lambda d: ind.cci(d), lambda d: ind.coppock(d["close"]), lambda d: ind.disparity(d["close"]),
    lambda d: ind.kst(d["close"]), lambda d: ind.macd(d["close"]), lambda d: ind.rsi(d["close"]), lambda d: ind.rvi(d),
    lambda d: ind.stoch(d), lambda d: ind.tsi(d["close"]), lambda d: ind.williams_r(d), lambda d: ind.adx(d),
    lambda d: ind.aroon(d), lambda d: ind.choppiness(d), lambda d: ind.bollinger(d["close"]), lambda d: ind.keltner(d),
    lambda d: ind.supertrend(d), lambda d: ind.atr(d), lambda d: ind.wma(d["close"], 10),
])
def test_indicators_use_no_future_data(ohlcv, fn):
    full = fn(ohlcv)
    for cut in (120, 333):
        part = fn(ohlcv.iloc[:cut])
        pd.testing.assert_frame_equal(pd.DataFrame(part), pd.DataFrame(full).iloc[:cut], check_names=False)


def test_missing_column_has_a_clear_error():
    with pytest.raises(KeyError, match="'high'"):
        ind.williams_r(pd.DataFrame({"close": [1.0, 2.0]}), 2)
