"""Backtester: signals -> positions (start flat, forward-fill, one-bar delay) -> returns after costs -> metrics.

A signal decided at bar t's close is first held over bar t+1's close-to-close return (``position.shift(1)``), which
removes the originals' look-ahead (they applied day t's position to day t's own return). Costs are charged in basis
points of the traded notional each time the position changes. Long-only unless ``allow_short``. Research only.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .signals import to_positions
from .strategies import create, names
from .strategies.base import Strategy

METRICS = {  # key: (label, format: "ret" signed %, "pct" %, "num" 2 decimals, "int")
    "total_return": ("Total return", "ret"),
    "cagr": ("CAGR", "ret"),
    "volatility": ("Annual volatility", "pct"),
    "sharpe": ("Sharpe", "num"),
    "sortino": ("Sortino", "num"),
    "max_drawdown": ("Max drawdown", "ret"),
    "exposure": ("Exposure", "pct"),
    "trades": ("Trades", "int"),
    "win_rate": ("Win rate", "pct"),
    "avg_trade": ("Average trade", "ret"),
}


@dataclass(frozen=True)
class BacktestConfig:
    """Costs and accounting. ``legacy=True`` reproduces the originals: fully invested before the first signal and
    each bar's position applied to that same bar's return (look-ahead). Use it only to compare with old results."""

    commission_bps: float = 0.0
    slippage_bps: float = 0.0
    allow_short: bool = False
    periods_per_year: int = 252
    risk_free_rate: float = 0.0
    legacy: bool = False

    @property
    def cost_rate(self) -> float:
        """Cost per unit of notional traded (commission + slippage)."""
        return (self.commission_bps + self.slippage_bps) / 10_000.0


@dataclass(frozen=True)
class Trade:
    """One round trip. ``open`` trades are marked to the last close and pay no exit cost."""

    entry_date: pd.Timestamp
    exit_date: pd.Timestamp
    side: int
    entry_price: float
    exit_price: float
    bars: int
    net_return: float
    open: bool


@dataclass
class BacktestResult:
    """Everything a backtest produced. ``positions`` is what was held during each bar's return."""

    close: pd.Series
    signals: pd.Series
    positions: pd.Series
    returns: pd.Series
    benchmark: pd.Series
    trades: list[Trade]
    metrics: pd.DataFrame
    config: BacktestConfig
    indicators: pd.DataFrame | None = None
    strategy: Strategy | None = None
    extra: dict = field(default_factory=dict)

    @property
    def equity(self) -> pd.Series:
        """Growth of 1 for the strategy."""
        return (1 + self.returns).cumprod().rename("strategy")

    @property
    def benchmark_equity(self) -> pd.Series:
        """Growth of 1 for buy-and-hold."""
        return (1 + self.benchmark).cumprod().rename("buy_and_hold")

    def trades_frame(self) -> pd.DataFrame:
        return pd.DataFrame([t.__dict__ for t in self.trades])

    def summary(self, title: str = "") -> str:
        """The metrics table as text, strategy next to buy-and-hold."""
        return (f"{title}\n" if title else "") + format_metrics(self.metrics).to_string()


# ---- core ---------------------------------------------------------------------------------------------------
def _close(prices: pd.DataFrame | pd.Series) -> pd.Series:
    return (prices["close"] if isinstance(prices, pd.DataFrame) else prices).astype(float)


def held_positions(signals: pd.Series, config: BacktestConfig) -> pd.Series:
    """Position held during each bar's return: decided at the previous close, flat before the first buy."""
    if config.legacy:
        return to_positions(signals, config.allow_short, start=1.0)
    return to_positions(signals, config.allow_short).shift(1).fillna(0.0)


def _trades(close: pd.Series, held: pd.Series, cost: float) -> list[Trade]:
    """Round trips from runs of constant non-zero position. Entry at the close before the first held bar."""
    pos, px, idx = held.to_numpy(), close.to_numpy(), close.index
    rets = np.concatenate([[0.0], px[1:] / px[:-1] - 1.0])
    out: list[Trade] = []
    i, n = 0, len(pos)
    while i < n:
        if pos[i] == 0:
            i += 1
            continue
        j = i
        while j + 1 < n and pos[j + 1] == pos[i]:
            j += 1
        entry = max(i - 1, 0)
        side = int(np.sign(pos[i]))
        is_open = j == n - 1
        gross = float(np.prod(1.0 + pos[i] * rets[i:j + 1]))
        net = gross * (1 - cost * abs(pos[i])) * (1.0 if is_open else (1 - cost * abs(pos[i]))) - 1.0
        out.append(Trade(idx[entry], idx[j], side, float(px[entry]), float(px[j]), j - i + 1, net, is_open))
        i = j + 1
    return out


def performance(returns: pd.Series, positions: pd.Series, trades: list[Trade],
                periods_per_year: int = 252, risk_free_rate: float = 0.0) -> dict[str, float]:
    """Total return, CAGR, volatility, Sharpe, Sortino, max drawdown, exposure, trades, win rate, average trade."""
    r = returns.astype(float)
    eq = (1 + r).cumprod()
    total = float(eq.iloc[-1] - 1) if len(eq) else 0.0
    if isinstance(r.index, pd.DatetimeIndex) and len(r) > 1:
        years = (r.index[-1] - r.index[0]).days / 365.25
    else:
        years = len(r) / periods_per_year
    end = 1 + total
    cagr = end ** (1 / years) - 1 if years > 0 and end > 0 else math.nan
    std = float(r.std(ddof=1)) if len(r) > 1 else math.nan
    excess = r - risk_free_rate / periods_per_year
    root = math.sqrt(periods_per_year)
    sharpe = float(excess.mean() / std * root) if std and std > 0 else math.nan
    downside = math.sqrt(float((excess.clip(upper=0) ** 2).mean())) if len(r) else math.nan
    sortino = float(excess.mean() / downside * root) if downside and downside > 0 else math.nan
    curve = np.concatenate([[1.0], eq.to_numpy()])
    max_dd = float((curve / np.maximum.accumulate(curve) - 1).min())
    nets = [t.net_return for t in trades]
    return {
        "total_return": total, "cagr": cagr, "volatility": std * root if std == std else math.nan,
        "sharpe": sharpe, "sortino": sortino, "max_drawdown": max_dd,
        "exposure": float((positions != 0).mean()) if len(positions) else 0.0,
        "trades": float(len(trades)), "win_rate": float(np.mean([x > 0 for x in nets])) if nets else math.nan,
        "avg_trade": float(np.mean(nets)) if nets else math.nan,
    }


def backtest(prices: pd.DataFrame | pd.Series, signals: pd.Series, config: BacktestConfig | None = None,
             **overrides: object) -> BacktestResult:
    """Backtest a signal series (+1 buy, -1 sell, 0) on close prices. ``overrides`` replace config fields."""
    cfg = replace(config or BacktestConfig(), **overrides) if overrides else (config or BacktestConfig())
    close = _close(prices)
    if close.empty:
        raise ValueError("no prices to backtest")
    sig = signals.reindex(close.index).fillna(0).astype(int).rename("signal")
    rets = close.pct_change().fillna(0.0)
    held = held_positions(sig, cfg)
    turnover = held.diff().abs()
    turnover.iloc[0] = abs(held.iloc[0])
    strat = (held * rets - turnover * cfg.cost_rate).rename("strategy")
    bench = rets.copy().rename("buy_and_hold")
    bench.iloc[0] -= cfg.cost_rate
    trades = _trades(close, held, cfg.cost_rate)
    bh_trade = Trade(close.index[0], close.index[-1], 1, float(close.iloc[0]), float(close.iloc[-1]), len(close),
                     float((1 + bench).prod() - 1), True)
    ones = pd.Series(1.0, index=close.index)
    metrics = pd.DataFrame({
        "strategy": performance(strat, held, trades, cfg.periods_per_year, cfg.risk_free_rate),
        "buy_and_hold": performance(bench, ones, [bh_trade], cfg.periods_per_year, cfg.risk_free_rate),
    })
    return BacktestResult(close=close, signals=sig, positions=held.rename("position"), returns=strat, benchmark=bench,
                          trades=trades, metrics=metrics, config=cfg)


def format_metrics(metrics: pd.DataFrame) -> pd.DataFrame:
    """Metrics as display strings with readable labels."""
    def fmt(v: float, kind: str) -> str:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return "-"
        if kind == "ret":
            return f"{v:+.2%}"
        if kind == "pct":
            return f"{v:.1%}"
        return f"{int(v)}" if kind == "int" else f"{v:.2f}"

    rows = {label: [fmt(metrics.loc[k, c], kind) for c in metrics.columns]
            for k, (label, kind) in METRICS.items() if k in metrics.index}
    return pd.DataFrame.from_dict(rows, orient="index", columns=[str(c).replace("_", " ") for c in metrics.columns])


# ---- running strategies -------------------------------------------------------------------------------------
def run_strategy(strategy: Strategy, prices: pd.DataFrame, start: str | pd.Timestamp | None = None,
                 config: BacktestConfig | None = None) -> BacktestResult:
    """Signals from ``strategy`` (indicators warmed up on the history before ``start``), then a backtest from
    ``start``. A legacy strategy only sees the history its original script fetched (``legacy_warmup_days``)."""
    cfg = config or BacktestConfig(legacy=strategy.legacy)
    data = prices
    if strategy.legacy and start is not None:
        data = prices[prices.index >= pd.Timestamp(start) - pd.Timedelta(days=strategy.legacy_warmup_days)]
    out = strategy.run(data, start)
    res = backtest(data.loc[out.signals.index], out.signals, cfg)
    res.indicators, res.strategy = out.indicators, strategy
    return res


def compare(prices: pd.DataFrame, start: str | pd.Timestamp | None = None, config: BacktestConfig | None = None,
            strategies: Iterable[str] | None = None, legacy: bool = False, sort_by: str = "sharpe",
            params: Mapping[str, Mapping[str, object]] | None = None) -> pd.DataFrame:
    """Run every registered strategy (or ``strategies``) on one price frame and rank them by ``sort_by``.

    The table has one row per strategy plus a ``buy_and_hold`` row, with the metric keys of :data:`METRICS`.
    """
    if sort_by not in METRICS:
        raise ValueError(f"sort_by must be one of {', '.join(METRICS)}")
    cfg = config or BacktestConfig(legacy=legacy)
    rows, bench = {}, None
    for name in strategies or names():
        strat = create(name, legacy=legacy, **dict((params or {}).get(name, {})))
        res = run_strategy(strat, prices, start, cfg)
        rows[name] = res.metrics["strategy"]
        bench = res.metrics["buy_and_hold"] if bench is None else bench
    table = pd.DataFrame(rows).T
    if bench is not None:
        table.loc["buy_and_hold"] = bench
    return table.sort_values(sort_by, ascending=False, na_position="last")


def legacy_vs_corrected(prices: pd.DataFrame, start: str | pd.Timestamp | None = None,
                        config: BacktestConfig | None = None,
                        strategies: Iterable[str] | None = None) -> pd.DataFrame:
    """Every strategy twice on the same prices: as the original scripts ran it and as corrected here.

    *Legacy*: the original rules and quirks (``legacy=True``), only the history the original fetched, fully invested
    before the first signal, each bar's position applied to that bar's own return, no costs. *Corrected*: the fixed
    rules, indicators warmed up on earlier bars, flat start, next-bar returns, and ``config``'s costs (none by default,
    so the two columns differ only by the fixes).

    Returns one row per strategy (in catalogue order) plus ``buy_and_hold``, with total return, CAGR, Sharpe, max
    drawdown and number of trades for each mode.
    """
    corrected_cfg = replace(config or BacktestConfig(), legacy=False)
    legacy_cfg = BacktestConfig(legacy=True, periods_per_year=corrected_cfg.periods_per_year,
                                risk_free_rate=corrected_cfg.risk_free_rate)
    keys = ("total_return", "cagr", "sharpe", "max_drawdown", "trades")
    rows: dict[str, dict[str, float]] = {}
    bench: pd.Series | None = None
    for name in strategies or names():
        old = run_strategy(create(name, legacy=True), prices, start, legacy_cfg).metrics["strategy"]
        new = run_strategy(create(name), prices, start, corrected_cfg)
        rows[name] = {**{f"legacy_{k}": old[k] for k in keys}, **{f"corrected_{k}": new.metrics["strategy"][k]
                                                                    for k in keys}}
        bench = new.metrics["buy_and_hold"] if bench is None else bench
    table = pd.DataFrame(rows).T
    if bench is not None:
        table.loc["buy_and_hold"] = {f"{mode}_{k}": bench[k] for mode in ("legacy", "corrected") for k in keys}
    return table
