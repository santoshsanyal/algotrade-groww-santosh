"""Position sizing and daily risk guard. Signals only: this project never places orders."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


def lots_for_risk(capital: float, risk_pct: float, entry: float, stop: float, lot_size: int) -> int:
    """Max whole lots so that (entry - stop) * qty <= capital * risk_pct%. 0 means skip the trade."""
    per_unit = abs(entry - stop)
    if per_unit <= 0 or lot_size <= 0:
        return 0
    budget = capital * risk_pct / 100
    return int(budget // (per_unit * lot_size))


def affordable(capital: float, max_pct: float, premium: float, lot_size: int) -> bool:
    """True if buying one lot (premium x lot size) fits within max_pct% of capital."""
    return premium * lot_size <= capital * max_pct / 100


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
