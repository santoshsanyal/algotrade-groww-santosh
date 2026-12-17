"""Every strategy's vectorized rules against the original scripts' ``for i in range(len(prices))`` loop.

For each strategy the buy/sell condition is written out bar by bar, as the originals do, on the same
indicator values, and run through the originals' ``signal`` state variable. The vectorized signals must match on
every bar, in both corrected and legacy mode. (The loops guard ``i - k >= 0``: the originals read ``x[-1]``, the
*last* element, on bar 0, but every indicator is NaN there so the result is the same.)
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algo_strategies import strategies as st
from conftest import make_ohlcv


@pytest.fixture(scope="module")
def prices() -> pd.DataFrame:
    return make_ohlcv(2500, seed=1)


def original_loop(n, buy_at, sell_at, sell_requires_long=False):
    """The originals' state machine, written as they write it."""
    signal, out, bought = 0, [], False
    for i in range(n):
        if buy_at(i):
            if signal != 1:
                signal, bought = 1, True
                out.append(1)
            else:
                out.append(0)
        elif sell_at(i) and (bought or not sell_requires_long):
            if signal != -1:
                signal = -1
                out.append(-1)
            else:
                out.append(0)
        else:
            out.append(0)
    return out


def above(x, i, level):
    """x crosses above level at bar i (level: number or array)."""
    lv = np.broadcast_to(level, x.shape)
    return i >= 1 and x[i - 1] < lv[i - 1] and x[i] > lv[i]


def below(x, i, level):
    lv = np.broadcast_to(level, x.shape)
    return i >= 1 and x[i - 1] > lv[i - 1] and x[i] < lv[i]


def run_of(x, i, bars, sign):
    """``bars`` bars on one side of 0, then the other side (Coppock / Disparity)."""
    if i < bars:
        return False
    if sign > 0:
        return all(x[i - k] < 0 for k in range(1, bars + 1)) and x[i] > 0
    return all(x[i - k] > 0 for k in range(1, bars + 1)) and x[i] < 0


def loop_rules(s: st.Strategy, df: pd.DataFrame, x: pd.DataFrame):
    p, legacy = s.params, s.legacy
    a = {c: x[c].to_numpy(dtype=float) for c in x.columns}
    c = df["close"].to_numpy(dtype=float)
    n = len(c)
    name = s.name
    if name == "ao":
        return lambda i: above(a["ao"], i, 0), lambda i: below(a["ao"], i, 0)
    if name == "cci":
        return lambda i: below(a["cci"], i, p.lower), lambda i: above(a["cci"], i, p.upper)
    if name in ("coppock", "disparity"):
        v = a[name]
        return lambda i: run_of(v, i, p.bars, 1), lambda i: run_of(v, i, p.bars, -1)
    if name in ("kst", "rvi", "tsi"):
        v = a[name]
        return lambda i: above(v, i, a["signal"]), lambda i: below(v, i, a["signal"])
    if name == "macd":
        return lambda i: a["macd"][i] > a["signal"][i], lambda i: a["macd"][i] < a["signal"][i]
    if name == "rsi":
        return lambda i: below(a["rsi"], i, p.lower), lambda i: above(a["rsi"], i, p.upper)
    if name == "stoch":
        k, d = a["k"], a["d"]
        return (lambda i: k[i] < p.lower and d[i] < p.lower and k[i] < d[i],
                lambda i: k[i] > p.upper and d[i] > p.upper and k[i] > d[i])
    if name == "williams_r":
        w = a["williams_r"]
        return lambda i: below(w, i, p.lower), lambda i: above(w, i, p.upper)
    if name == "adx":
        def up(i):
            return above(a["adx"], i, p.level)
        return (lambda i: up(i) and a["plus_di"][i] > a["minus_di"][i],
                lambda i: up(i) and a["minus_di"][i] > a["plus_di"][i])
    if name == "aroon":
        u, d = a["aroon_up"], a["aroon_down"]
        return (lambda i: u[i] >= p.strong and d[i] <= p.weak,
                lambda i: u[i] <= p.weak and d[i] >= p.strong)
    if name == "choppiness":
        def trending(i):
            return a["chop"][i] < p.level
        return (lambda i: a["macd"][i] > a["signal"][i] and trending(i),
                lambda i: a["macd"][i] < a["signal"][i] and trending(i))
    if name == "bollinger":
        return lambda i: below(c, i, a["lower"]), lambda i: above(c, i, a["upper"])
    if name == "keltner":
        lo, hi = a["lower"], a["upper"]
        if legacy:  # the original: today's signal from tomorrow's close
            return (lambda i: i + 1 < n and c[i] < lo[i] and c[i + 1] > c[i],
                    lambda i: i + 1 < n and c[i] > hi[i] and c[i + 1] < c[i])
        return (lambda i: i >= 1 and c[i - 1] < lo[i - 1] and c[i] > c[i - 1],
                lambda i: i >= 1 and c[i - 1] > hi[i - 1] and c[i] < c[i - 1])
    if name == "sma":
        return (lambda i: a["sma_fast"][i] > a["sma_slow"][i],
                lambda i: a["sma_slow"][i] > a["sma_fast"][i])
    if name == "supertrend":
        line = a["supertrend"]
        return (lambda i: i >= 1 and line[i - 1] > c[i - 1] and line[i] < c[i],
                lambda i: i >= 1 and line[i - 1] < c[i - 1] and line[i] > c[i])
    if name == "adx_rsi":
        def strong(i):
            return a["adx"][i] > p.adx_level
        return (lambda i: strong(i) and a["plus_di"][i] < a["minus_di"][i] and a["rsi"][i] < p.rsi_level,
                lambda i: strong(i) and a["plus_di"][i] > a["minus_di"][i] and a["rsi"][i] > p.rsi_level)
    if name == "bb_kc_rsi":
        def bands(i):
            if p.mode == "expansion":
                return a["bb_lower"][i] < a["kc_lower"][i] and a["bb_upper"][i] > a["kc_upper"][i]
            return a["bb_lower"][i] > a["kc_lower"][i] and a["bb_upper"][i] < a["kc_upper"][i]
        return (lambda i: bands(i) and a["rsi"][i] < p.lower,
                lambda i: bands(i) and a["rsi"][i] > p.upper)
    if name == "bb_stoch":
        k, d = a["k"], a["d"]
        lower_band = a["middle"] if legacy else a["lower"]  # legacy: the unpacking bug
        return (lambda i: below(k, i, p.lower) and below(d, i, p.lower) and c[i] < lower_band[i],
                lambda i: above(k, i, p.upper) and above(d, i, p.upper) and c[i] > a["upper"][i])
    if name == "stoch_macd":
        k, d, m, sg, t = a["k"], a["d"], a["macd"], a["signal"], p.threshold
        return (lambda i: k[i] < p.lower and d[i] < p.lower and m[i] < -t and sg[i] < -t,
                lambda i: k[i] > p.upper and d[i] > p.upper and m[i] > t and sg[i] > t)
    if name == "williams_r_macd":
        w, m, sg = a["williams_r"], a["macd"], a["signal"]
        return (lambda i: below(w, i, p.level) and m[i] > sg[i],
                lambda i: above(w, i, p.level) and m[i] < sg[i])
    raise AssertionError(f"no loop written for {name}")


CASES = [(name, legacy) for name in st.names() for legacy in (False, True)] + [
    ("bb_kc_rsi_squeeze", False),
]


@pytest.mark.parametrize(("name", "legacy"), CASES)
def test_vectorized_rules_match_the_original_loop(prices, name, legacy):
    squeeze = name == "bb_kc_rsi_squeeze"
    strategy = st.create("bb_kc_rsi", mode="squeeze") if squeeze else st.create(name, legacy=legacy)
    out = strategy.run(prices)
    buy_at, sell_at = loop_rules(strategy, prices, out.indicators)
    expected = original_loop(len(prices), buy_at, sell_at, strategy.sell_requires_long)
    if strategy.name == "bb_stoch" and legacy:
        expected[-1] = -1  # the original overwrote the last element with a sell
    got = out.signals.astype(int).tolist()
    assert len(got) == len(expected)
    bad = [i for i, (g, e) in enumerate(zip(got, expected)) if g != e]
    assert not bad, f"{name}: {len(bad)} bars differ, first at bar {bad[0]}: got {got[bad[0]]}, loop {expected[bad[0]]}"
    assert any(expected), f"{name} never signals on the test data, so the check proves nothing"


@pytest.mark.parametrize("name", st.names())
def test_changing_later_prices_never_changes_earlier_signals(prices, name):
    strategy = st.create(name)
    base = strategy.generate_signals(prices)
    shocked = prices.copy()
    shocked.iloc[1500:] *= 1.3
    shocked.iloc[1600:, shocked.columns.get_loc("close")] *= 0.8
    after = strategy.generate_signals(shocked)
    pd.testing.assert_series_equal(after.iloc[:1500], base.iloc[:1500])
