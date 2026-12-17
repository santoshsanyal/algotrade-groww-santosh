"""All 23 strategies: registry, signal shape, no look-ahead, and the strategy-specific fixes."""

from __future__ import annotations

import dataclasses

import numpy as np
import pandas as pd
import pytest

from algo_strategies import strategies as st
from conftest import make_ohlcv

ALL = st.names()


@pytest.fixture(scope="module")
def long_ohlcv() -> pd.DataFrame:
    return make_ohlcv(n=1500, seed=11)


def test_registry_has_the_23_strategies():
    assert len(ALL) == 23 and len(set(ALL)) == 23
    assert ALL[0] == "ao" and ALL[-1] == "williams_r_macd"
    files = {st.get(n).original_file for n in ALL}
    assert len(files) == 23 and all(f.endswith(".py") for f in files)
    assert st.get("Williams%R_MACD.py").name == "williams_r_macd"
    assert st.get("RSI").name == "rsi"
    with pytest.raises(KeyError):
        st.get("nope")


@pytest.mark.parametrize("name", ALL)
def test_signals_shape_and_alternation(long_ohlcv, name):
    strat = st.create(name)
    assert dataclasses.is_dataclass(strat.params) and strat.params.legacy is False
    sig = strat.generate_signals(long_ohlcv)
    assert sig.index.equals(long_ohlcv.index)
    assert set(np.unique(sig)) <= {-1, 0, 1}
    nz = sig[sig != 0].to_numpy()
    assert (nz[1:] != nz[:-1]).all(), "a signal repeated the same direction"


@pytest.mark.parametrize("name", ALL)
def test_no_look_ahead(long_ohlcv, name):
    """Truncating future data must not change past signals."""
    strat = st.create(name)
    full = strat.generate_signals(long_ohlcv)
    for cut in (400, 777, 1234):
        part = strat.generate_signals(long_ohlcv.iloc[:cut])
        pd.testing.assert_series_equal(part, full.iloc[:cut])
    start = long_ohlcv.index[500]
    full_s = strat.generate_signals(long_ohlcv, start=start)
    part_s = strat.generate_signals(long_ohlcv.iloc[:900], start=start)
    pd.testing.assert_series_equal(part_s, full_s.iloc[:len(part_s)])


@pytest.mark.parametrize("name", ALL)
def test_legacy_mode_runs(long_ohlcv, name):
    sig = st.create(name, legacy=True).generate_signals(long_ohlcv)
    assert set(np.unique(sig)) <= {-1, 0, 1}


def test_common_strategies_trade_on_random_data(long_ohlcv):
    for name in ("ao", "cci", "coppock", "disparity", "kst", "macd", "rsi", "rvi", "stoch", "tsi", "williams_r",
                 "aroon", "bollinger", "keltner", "sma", "supertrend"):
        sig = st.create(name).generate_signals(long_ohlcv)
        assert (sig == 1).sum() >= 2 and (sig == -1).sum() >= 2, name


def test_start_trims_and_restarts_the_state_machine(long_ohlcv):
    out = st.create("macd").run(long_ohlcv, start="2019-06-03")
    assert out.signals.index[0] >= pd.Timestamp("2019-06-03")
    assert out.indicators.index.equals(out.signals.index)
    first = out.signals[out.signals != 0]
    assert first.index[0] >= pd.Timestamp("2019-06-03")


def _keltner_scenario() -> pd.DataFrame:
    """Quiet prices, then a close far below the lower channel on bar 40 and a higher close on bar 41."""
    close = [100 + 0.4 * np.sin(i) for i in range(40)] + [90.0, 92.0, 93.0, 94.0]
    c = np.array(close)
    idx = pd.bdate_range("2024-01-01", periods=len(c))
    return pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c}, index=idx)


def test_keltner_confirms_on_the_next_bar_without_look_ahead():
    df = _keltner_scenario()
    sig = st.create("keltner").generate_signals(df)
    assert sig.iloc[40] == 0 and sig.iloc[41] == 1
    assert (sig.iloc[:40] == 0).all()
    # deciding bar 41 needs nothing after bar 41
    assert st.create("keltner").generate_signals(df.iloc[:42]).iloc[41] == 1


def test_keltner_legacy_looks_ahead():
    df = _keltner_scenario()
    legacy = st.create("keltner", legacy=True)
    assert legacy.generate_signals(df).iloc[40] == 1  # decided with bar 41's close
    assert legacy.generate_signals(df.iloc[:41]).iloc[40] == 0  # ...which is why it changes when the future is cut


def test_bollinger_strategy_band_order(long_ohlcv):
    bb = st.create("bollinger").run(long_ohlcv).indicators.dropna()
    assert ((bb["lower"] < bb["middle"]) & (bb["middle"] < bb["upper"])).all()


def test_bb_kc_rsi_modes(long_ohlcv):
    exp = st.create("bb_kc_rsi").run(long_ohlcv)
    sq = st.create("bb_kc_rsi", mode="squeeze").run(long_ohlcv)
    x = exp.indicators
    expansion = (x["bb_lower"] < x["kc_lower"]) & (x["bb_upper"] > x["kc_upper"])
    assert not (exp.buy & ~expansion).any()
    assert not (sq.buy & expansion).any()
    with pytest.raises(ValueError):
        st.create("bb_kc_rsi", mode="sideways").run(long_ohlcv)


def test_bb_stoch_legacy_bugs(long_ohlcv):
    legacy = st.create("bb_stoch", legacy=True).run(long_ohlcv)
    fixed = st.create("bb_stoch").run(long_ohlcv)
    assert legacy.signals.iloc[-1] == -1  # forced closing sell
    x, c = fixed.indicators, long_ohlcv["close"]
    assert not (fixed.buy & ~(c < x["lower"])).any()  # real lower band
    assert not (legacy.buy & ~(c < x["middle"])).any()  # original: the SMA


def test_stoch_macd_never_sells_before_a_buy_and_can_normalize(long_ohlcv):
    sig = st.create("stoch_macd", threshold=0.2).generate_signals(long_ohlcv)
    nz = sig[sig != 0]
    assert len(nz) and nz.iloc[0] == 1
    raw = st.create("stoch_macd").run(long_ohlcv).indicators["macd"]
    norm = st.create("stoch_macd", normalize=True).run(long_ohlcv).indicators["macd"]
    np.testing.assert_allclose(norm, raw * 100 / long_ohlcv["close"])


def test_parse_params():
    p = st.parse_params(st.get("kst"), ["signal=12", "rocs=5,10,15,20", "legacy=true"])
    assert p.signal == 12 and p.rocs == (5, 10, 15, 20) and p.legacy is True
    with pytest.raises(ValueError, match="no parameter"):
        st.parse_params(st.get("rsi"), ["length=3"])
    with pytest.raises(ValueError, match="key=value"):
        st.parse_params(st.get("rsi"), ["14"])


def test_missing_columns_are_reported():
    with pytest.raises(KeyError, match="needs columns"):
        st.create("adx").generate_signals(pd.DataFrame({"close": [1.0, 2.0]}))


def test_defaults_from_the_originals():
    assert st.get("choppiness").default_symbol == "TSLA"
    assert st.get("adx_rsi").warmup_days >= 3650
    assert st.get("kst").legacy_warmup_days == 365
