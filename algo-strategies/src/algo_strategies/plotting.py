"""Charts in the original scripts' style: matplotlib ``fivethirtyeight``, figsize (20, 10), the price on top with
green ``^`` buy and red ``v`` sell markers, indicator panels below with grey dashed threshold lines, and histogram bars
in #26a69a (positive / rising) and #ef5350 (negative / falling)."""

from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.figure import Figure

from .backtest import BacktestResult
from .strategies.base import Panel, PlotSpec

UP, DOWN = "#26a69a", "#ef5350"
FIGSIZE = (20, 10)
STYLE = "fivethirtyeight"


def _hist_colors(values: pd.Series, mode: str) -> list[str]:
    if mode == "change":
        prev = values.shift(1)
        return [UP if v > p else DOWN for v, p in zip(values, prev, strict=True)]
    return [UP if v >= 0 else DOWN for v in values]


def _draw_panel(ax, ind: pd.DataFrame, panel: Panel) -> None:
    if panel.hist:
        h = ind[panel.hist].dropna()
        ax.bar(h.index, h.to_numpy(), color=_hist_colors(h, panel.hist_colors), width=1.0, label=panel.hist.upper())
    for line in panel.lines:
        ax.plot(ind.index, ind[line.column], color=line.color, linestyle=line.style, linewidth=line.width,
                label=line.label or line.column.upper())
    for level in panel.hlines:
        ax.axhline(level, color="grey", linestyle="--", linewidth=1.5)
    ax.set_title(panel.title)
    if panel.lines:
        ax.legend(loc="upper left", fontsize=10)


def plot_strategy(prices: pd.DataFrame | pd.Series, signals: pd.Series, indicators: pd.DataFrame, spec: PlotSpec,
                  title: str) -> Figure:
    """Price with buy/sell markers and the strategy's overlays, then one panel per indicator group."""
    close = (prices["close"] if isinstance(prices, pd.DataFrame) else prices).reindex(signals.index)
    ind = indicators.reindex(signals.index)
    n = len(spec.panels)
    panel_rows = 5 if n <= 1 else 4
    rows = 5 + n * (panel_rows + 1)
    with plt.style.context(STYLE):
        fig = plt.figure(figsize=FIGSIZE)
        ax1 = plt.subplot2grid((rows, 1), (0, 0), rowspan=5, colspan=1, fig=fig)
        ax1.plot(close.index, close, linewidth=2.5, color="#2196f3", label="CLOSE PRICES")
        for line in spec.overlays:
            ax1.plot(ind.index, ind[line.column], color=line.color, linestyle=line.style, linewidth=line.width,
                     label=line.label or line.column.upper())
        ax1.plot(close.index, close.where(signals == 1), marker="^", markersize=12, color="green", linewidth=0,
                 label="BUY SIGNAL")
        ax1.plot(close.index, close.where(signals == -1), marker="v", markersize=12, color="r", linewidth=0,
                 label="SELL SIGNAL")
        ax1.legend(loc="upper left", fontsize=10)
        ax1.set_title(title)
        for k, panel in enumerate(spec.panels):
            ax = plt.subplot2grid((rows, 1), (5 + k * (panel_rows + 1) + 1, 0), rowspan=panel_rows, colspan=1,
                                  sharex=ax1, fig=fig)
            _draw_panel(ax, ind, panel)
    return fig


def plot_equity(result: BacktestResult, title: str) -> Figure:
    """Cumulative and daily returns of the strategy against buy-and-hold."""
    with plt.style.context(STYLE):
        fig, (top, bottom) = plt.subplots(2, 1, figsize=FIGSIZE, sharex=True, gridspec_kw={"height_ratios": [3, 2]})
        top.plot(result.equity.index, 100 * (result.equity - 1), linewidth=2.5, color="#2196f3", label="STRATEGY")
        top.plot(result.benchmark_equity.index, 100 * (result.benchmark_equity - 1), linewidth=2.0, color="grey",
                 label="BUY AND HOLD")
        top.set_ylabel("CUMULATIVE RETURN (%)")
        top.set_title(title)
        top.legend(loc="upper left", fontsize=10)
        bottom.plot(result.benchmark.index, 100 * result.benchmark, linewidth=1.0, color="grey", alpha=0.7,
                    label="BUY AND HOLD")
        bottom.plot(result.returns.index, 100 * result.returns, linewidth=1.0, color="#2196f3", label="STRATEGY")
        bottom.set_ylabel("DAILY RETURN (%)")
        bottom.legend(loc="upper left", fontsize=10)
    return fig


def plot_result(result: BacktestResult, symbol: str) -> tuple[Figure, Figure]:
    """Both charts for a :func:`~algo_strategies.backtest.run_strategy` result, titled with the real symbol."""
    if result.strategy is None or result.indicators is None:
        raise ValueError("plot_result needs a result from run_strategy (it carries the strategy and indicators)")
    s = result.strategy
    name = s.title.upper() + (" (LEGACY)" if s.legacy else "")
    signals = plot_strategy(result.close, result.signals, result.indicators, s.plot_spec(),
                            f"{symbol.upper()} {name} TRADING SIGNALS")
    equity = plot_equity(result, f"{symbol.upper()} {name}: STRATEGY VS BUY AND HOLD")
    return signals, equity


def save(fig: Figure, path: str | Path, dpi: int = 100) -> Path:
    """Save and close a figure, creating the folder."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(p, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    return p
