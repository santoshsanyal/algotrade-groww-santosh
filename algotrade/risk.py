"""Position sizing and daily risk guard. Signals only: this project never places orders."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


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
