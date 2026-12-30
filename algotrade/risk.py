"""Position sizing and daily risk guard. Signals only: this project never places orders."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

TICK = 0.05                 # option price step on NSE
STOP_SLIP_PCT = 1.5         # replays: a stop-loss hit inside a 5-minute candle sells this % below the stop
SLIPPAGE_MIN_TICKS = 1.0    # slippage is at least this many ticks a side (0.5% of a ₹2 option is less than a tick)


def stop_sell_price(stop: float, slip: float, low: float | None = None) -> float:
    """Where a stop-loss hit inside a candle sells in a replay: `slip` (a share) below the stop, on the 0.05 tick,
    and never below the candle's low when it is known. Live prices jump past a stop: on the first 24 paper trades,
    stop-losses sold a median 1.8% below the stop and break-even stops 0.9% below."""
    if slip <= 0:
        return round(float(stop), 2)
    px = math.floor(float(stop) * (1 - slip) / TICK + 1e-6) * TICK
    return round(px if low is None else max(float(low), px), 2)


def slippage_for(entry: float, pct_share: float, min_ticks: float = 0.0) -> float:
    """Slippage as a share of the premium, each side: `pct_share`, or `min_ticks` ticks if that is more."""
    return max(pct_share, min_ticks * TICK / entry) if entry > 0 else pct_share


def charges(buy_value: float, sell_value: float, orders: int = 2, brokerage: float = 20.0) -> float:
    """Approximate charges on NSE options (rupees) for buy_value bought and sell_value sold in `orders` orders:
    brokerage per order, STT 0.1% of the sell value, exchange charges ~0.0355% and SEBI fee on turnover, stamp
    duty 0.003% on the buy, and 18% GST on brokerage, exchange charges and SEBI fee."""
    turnover = buy_value + sell_value
    exch, sebi = 0.000355 * turnover, 0.000001 * turnover
    return orders * brokerage + 0.001 * sell_value + exch + sebi + 0.00003 * buy_value + 0.18 * (orders * brokerage + exch + sebi)


def lots_for_risk(capital: float, risk_pct: float, entry: float, stop: float, lot_size: int) -> int:
    """Max whole lots so that (entry - stop) * qty <= capital * risk_pct%. 0 means skip the trade."""
    per_unit = abs(entry - stop)
    if per_unit <= 0 or lot_size <= 0:
        return 0
    budget = capital * risk_pct / 100
    return int(budget // (per_unit * lot_size))


@dataclass
class DailyRiskGuard:
    capital: float
    daily_max_loss_pct: float
    max_trades: int
    day: date = field(default_factory=date.today)
    realised_pnl: float = 0.0
    trades: int = 0

    def _roll(self, today: date) -> None:
        if today != self.day:
            self.day, self.realised_pnl, self.trades = today, 0.0, 0

    def can_trade(self, today: date | None = None) -> tuple[bool, str]:
        self._roll(today or date.today())
        if self.realised_pnl <= -self.capital * self.daily_max_loss_pct / 100:
            return False, "daily loss limit reached"
        if self.trades >= self.max_trades:
            return False, "max trades for the day reached"
        return True, "ok"

    def record(self, pnl: float, today: date | None = None) -> None:
        self._roll(today or date.today())
        self.trades += 1
        self.realised_pnl += pnl
