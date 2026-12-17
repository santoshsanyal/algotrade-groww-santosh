"""Backtester: hand-computed returns, costs, trades and metrics; flat start; next-bar trading; batch ranking."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from algo_strategies import strategies as st
from algo_strategies.backtest import (
    BacktestConfig,
    backtest,
    compare,
    format_metrics,
    held_positions,
    legacy_vs_corrected,
    performance,
    run_strategy,
)
from algo_strategies.signals import to_positions
from algo_strategies.strategies import create, names
from conftest import make_ohlcv

IDX = pd.bdate_range("2024-01-01", periods=5)
CLOSE = pd.Series([100.0, 110.0, 121.0, 108.9, 108.9], index=IDX)
SIG = pd.Series([1, 0, -1, 0, 0], index=IDX)


def test_trades_on_the_next_bar():
    res = backtest(CLOSE, SIG)
    assert res.positions.tolist() == [0, 1, 1, 0, 0]  # bought at bar 0's close, held over bars 1-2
    np.testing.assert_allclose(res.returns, [0, 0.1, 0.1, 0, 0])
    assert res.metrics.loc["total_return", "strategy"] == pytest.approx(0.21)
    (t,) = res.trades
    got = (t.entry_date, t.exit_date, t.entry_price, t.exit_price, t.bars, t.open)
    assert got == (IDX[0], IDX[2], 100, 121, 2, False)
    assert t.net_return == pytest.approx(0.21)


def test_next_open_execution_by_hand():
    # buy signal at bar 0's close, filled at bar 1's open (105); sell at bar 2's close, filled at bar 3's open (115)
    prices = pd.DataFrame({"open": [99.0, 105.0, 118.0, 115.0, 108.0], "close": CLOSE.to_numpy()}, index=IDX)
    res = backtest(prices, SIG, execution="next_open")
    assert res.positions.tolist() == [0, 1, 1, 0, 0]
    # bar 1: open->close 105->110; bar 2: gap 110->118 and 118->121; bar 3: gap 121->115, then flat
    expected = [0, 110 / 105 - 1, 121 / 110 - 1, 115 / 121 - 1, 0]
    np.testing.assert_allclose(res.returns, expected)
    assert res.metrics.loc["total_return", "strategy"] == pytest.approx(115 / 105 - 1)
    (t,) = res.trades
    got = (t.entry_date, t.exit_date, t.entry_price, t.exit_price, t.bars, t.open)
    assert got == (IDX[1], IDX[3], 105, 115, 2, False)
    assert t.net_return == pytest.approx(115 / 105 - 1)
    costly = backtest(prices, SIG, execution="next_open", commission_bps=10)
    assert costly.trades[0].net_return == pytest.approx(115 / 105 * 0.999**2 - 1)
    with pytest.raises(ValueError, match="open"):
        backtest(CLOSE, SIG, execution="next_open")
    with pytest.raises(ValueError, match="execution"):
        backtest(prices, SIG, execution="vwap")


def test_next_open_trades_compound_to_the_equity_curve():
    prices = make_ohlcv(n=900, seed=5)
    res = run_strategy(st.create("macd"), prices, config=BacktestConfig(execution="next_open"))
    assert len(res.trades) > 10
    from_trades = float(np.prod([1 + t.net_return for t in res.trades]))
    assert from_trades == pytest.approx(float(res.equity.iloc[-1]), rel=1e-9)
    assert sum(t.bars for t in res.trades) == int((res.positions != 0).sum())


def test_legacy_accounting_reproduces_the_original_look_ahead():
    res = backtest(CLOSE, SIG, legacy=True)
    assert res.positions.tolist() == [1, 1, 0, 0, 0]  # starts invested, same-bar position
    assert res.metrics.loc["total_return", "strategy"] == pytest.approx(0.1)
    early = backtest(CLOSE, pd.Series([0, 0, 0, 0, 0], index=IDX), legacy=True)
    assert early.positions.tolist() == [1, 1, 1, 1, 1]


def test_costs_in_basis_points():
    res = backtest(CLOSE, SIG, commission_bps=10, slippage_bps=5)
    c = 0.0015
    np.testing.assert_allclose(res.returns, [0, 0.1 - c, 0.1, -c, 0])
    assert res.metrics.loc["total_return", "strategy"] == pytest.approx((1.1 - c) * 1.1 * (1 - c) - 1)
    assert res.trades[0].net_return == pytest.approx(1.21 * (1 - c) ** 2 - 1)
    assert res.metrics.loc["total_return", "buy_and_hold"] == pytest.approx((1 - c) * 1.089 - 1)


def test_starts_flat_and_handles_no_signals():
    res = backtest(CLOSE, pd.Series(0, index=IDX))
    assert (res.positions == 0).all() and (res.returns == 0).all()
    m = res.metrics["strategy"]
    assert m["trades"] == 0 and m["exposure"] == 0 and m["total_return"] == 0 and math.isnan(m["win_rate"])


def test_a_sell_before_any_buy_does_nothing():
    res = backtest(CLOSE, pd.Series([-1, 0, 1, 0, 0], index=IDX))
    assert res.positions.tolist() == [0, 0, 0, 1, 1]


def test_open_trade_at_the_end_is_marked_to_market():
    res = backtest(CLOSE, pd.Series([0, 1, 0, 0, 0], index=IDX), commission_bps=10)
    (t,) = res.trades
    assert t.open and t.exit_date == IDX[-1] and t.exit_price == 108.9
    assert t.net_return == pytest.approx((108.9 / 110) * (1 - 0.001) - 1)


def test_short_selling_when_allowed():
    sig = pd.Series([1, 0, -1, 0, 0], index=IDX)
    res = backtest(CLOSE, sig, allow_short=True)
    assert res.positions.tolist() == [0, 1, 1, -1, -1]
    np.testing.assert_allclose(res.returns, [0, 0.1, 0.1, 0.1, 0])
    assert [t.side for t in res.trades] == [1, -1]


def test_held_positions_are_the_decisions_shifted_by_one_bar():
    sig = pd.Series(np.random.default_rng(1).choice([-1, 0, 0, 0, 1], 300))
    held = held_positions(sig, BacktestConfig())
    pd.testing.assert_series_equal(held, to_positions(sig).shift(1).fillna(0.0))


def test_metrics_by_hand():
    idx = pd.to_datetime(["2020-01-01", "2020-07-01", "2020-10-01", "2021-01-01"])
    r = pd.Series([0.0, 0.1, -0.5, 0.2], index=idx)
    m = performance(r, pd.Series([0, 1, 1, 1], index=idx), [], periods_per_year=252)
    assert m["total_return"] == pytest.approx(1.1 * 0.5 * 1.2 - 1)
    assert m["max_drawdown"] == pytest.approx(0.55 / 1.1 - 1)
    years = (idx[-1] - idx[0]).days / 365.25
    assert m["cagr"] == pytest.approx(0.66 ** (1 / years) - 1)
    sd = r.std(ddof=1)
    assert m["volatility"] == pytest.approx(sd * math.sqrt(252))
    assert m["sharpe"] == pytest.approx(r.mean() / sd * math.sqrt(252))
    assert m["sortino"] == pytest.approx(r.mean() / math.sqrt((0.5 ** 2) / 4) * math.sqrt(252))
    assert m["exposure"] == pytest.approx(0.75)


def test_drawdown_counts_a_loss_on_the_first_bar():
    r = pd.Series([-0.1, 0.05], index=pd.bdate_range("2024-01-01", periods=2))
    assert performance(r, r * 0, [])["max_drawdown"] == pytest.approx(-0.1)


def test_format_metrics():
    table = format_metrics(backtest(CLOSE, SIG).metrics)
    assert list(table.columns) == ["strategy", "buy and hold"]
    assert table.loc["Total return", "strategy"] == "+21.00%" and table.loc["Trades", "strategy"] == "1"


def test_run_strategy_and_compare_rank_all_23():
    prices = make_ohlcv(n=900, seed=5)
    res = run_strategy(st.create("rsi"), prices, start=prices.index[300], config=BacktestConfig(commission_bps=5))
    assert res.close.index[0] == prices.index[300] and res.indicators is not None
    table = compare(prices, start=prices.index[300], sort_by="sharpe")
    assert len(table) == 24 and "buy_and_hold" in table.index
    sharpe = table["sharpe"].dropna()
    assert (sharpe.diff().dropna() <= 1e-12).all()
    with pytest.raises(ValueError):
        compare(prices, sort_by="luck")


def test_legacy_strategy_sees_only_its_original_history():
    prices = make_ohlcv(n=900, seed=5)
    start = prices.index[600]
    legacy = run_strategy(st.create("ao", legacy=True), prices, start=start)
    assert legacy.indicators["ao"].isna().iloc[0]  # no warm-up in the original AO script
    fixed = run_strategy(st.create("ao"), prices, start=start)
    assert fixed.indicators["ao"].notna().all()


def test_legacy_vs_corrected_isolates_the_fixes():
    prices = make_ohlcv(n=1500, seed=3)
    start = prices.index[900]
    table = legacy_vs_corrected(prices, start=start)
    assert list(table.index[:-1]) == names() and table.index[-1] == "buy_and_hold"
    # each column agrees with a direct run in that mode
    old = run_strategy(create("macd", legacy=True), prices, start, BacktestConfig(legacy=True))
    new = run_strategy(create("macd"), prices, start, BacktestConfig())
    assert table.loc["macd", "legacy_total_return"] == pytest.approx(old.metrics.loc["total_return", "strategy"])
    assert table.loc["macd", "corrected_total_return"] == pytest.approx(new.metrics.loc["total_return", "strategy"])
    bh = table.loc["buy_and_hold"]
    assert bh["legacy_total_return"] == pytest.approx(bh["corrected_total_return"])
    costly = legacy_vs_corrected(prices, start=start, config=BacktestConfig(commission_bps=10),
                                 strategies=["macd"])
    assert costly.loc["macd", "corrected_total_return"] < table.loc["macd", "corrected_total_return"]
    assert costly.loc["macd", "legacy_total_return"] == table.loc["macd", "legacy_total_return"]
