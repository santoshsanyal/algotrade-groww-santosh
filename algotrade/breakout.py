"""Breakout signals (guidance only; nothing here places orders).

A breakout fires on a *closed* 5-minute candle of the underlying when the close moves
beyond a key level by a small ATR buffer:

- ORB   : the 09:15–09:30 opening range high / low (active from 09:30)
- PDH/PDL: previous day's high / low
- RANGE : high / low of the last N candles when that range is tight (consolidation)

Upside breakout -> BUY CE.  Downside breakout -> BUY PE.
Each level fires at most once per day per direction.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time

import pandas as pd

from . import indicators as ind
from .timeutil import IST


def ist_times(s: pd.Series) -> pd.Series:
    """Candle times as one consistent IST series, even when some carry a fixed +05:30 offset (from the database)
    and others the Asia/Kolkata zone (live candles)."""
    try:
        t = pd.to_datetime(s)
    except (ValueError, TypeError):
        return pd.to_datetime(s, utc=True).dt.tz_convert(IST)
    return t.dt.tz_convert(IST) if t.dt.tz is not None else t


@dataclass
class Breakout:
    time: datetime
    underlying: str
    direction: str            # "UP" or "DOWN"
    kind: str                 # ORB / PDH / PDL / RANGE
    level: float
    close: float
    atr: float
    stop_underlying: float    # underlying price that would invalidate the breakout


@dataclass
class BreakoutParams:
    orb_minutes: int = 15
    buffer_atr: float = 0.10          # close must clear the level by this many ATRs
    stop_atr: float = 0.50            # invalidation: back inside the level by this many ATRs
    range_bars: int = 12              # consolidation lookback (12 x 5m = 1 hour)
    range_max_atr: float = 2.5        # range is "tight" if its height <= this many ATRs
    atr_period: int = 14
    session_open: time = time(9, 15)
    first_signal_after: time = time(9, 30)
    no_signal_after: time = time(14, 45)


@dataclass
class BreakoutDetector:
    underlying: str
    params: BreakoutParams = field(default_factory=BreakoutParams)
    prev_day_high: float | None = None
    prev_day_low: float | None = None
    _fired: dict = field(default_factory=dict)   # (date, kind, direction) -> True

    def _once(self, d: date, kind: str, direction: str) -> bool:
        key = (d, kind, direction)
        if key in self._fired:
            return False
        self._fired[key] = True
        return True

    def check(self, candles: pd.DataFrame) -> list[Breakout]:
        """candles: closed 5-min candles with columns time, open, high, low, close (oldest first)."""
        p = self.params
        if len(candles) < 3:
            return []
        df = candles.reset_index(drop=True)
        t = ist_times(df["time"])
        df = df.assign(time=t)
        last_t = t.iloc[-1]
        bar_close_time = (last_t + pd.Timedelta(minutes=5)).time()
        if not (p.first_signal_after <= bar_close_time <= p.no_signal_after):
            return []
        today = df[t.dt.date == last_t.date()]
        a = float(ind.atr(df, p.atr_period).iloc[-1])
        if not a or pd.isna(a):
            return []
        c, prev_c = float(df["close"].iloc[-1]), float(df["close"].iloc[-2])
        buf = p.buffer_atr * a
        out: list[Breakout] = []

        def up(kind, level):
            if level is not None and c > level + buf and prev_c <= level + buf and self._once(last_t.date(), kind, "UP"):
                out.append(Breakout(last_t.to_pydatetime(), self.underlying, "UP", kind, level, c, a, level - p.stop_atr * a))

        def down(kind, level):
            if level is not None and c < level - buf and prev_c >= level - buf and self._once(last_t.date(), kind, "DOWN"):
                out.append(Breakout(last_t.to_pydatetime(), self.underlying, "DOWN", kind, level, c, a, level + p.stop_atr * a))

        # the opening range needs the day's first candles (09:15 onwards); without them it would be the range of
        # whatever came first after a late start, so it is skipped
        first = today["time"].min()
        orb = ind.opening_range(today, p.orb_minutes) if first.time() <= p.session_open else None
        if orb:
            up("ORB", orb[0])
            down("ORB", orb[1])
        up("PDH", self.prev_day_high)
        down("PDL", self.prev_day_low)

        hist = today.iloc[:-1].tail(p.range_bars)
        if len(hist) == p.range_bars:
            hi, lo = float(hist["high"].max()), float(hist["low"].min())
            if hi - lo <= p.range_max_atr * a:
                up("RANGE", hi)
                down("RANGE", lo)
        return out


@dataclass
class TradeCard:
    time: datetime
    underlying: str
    action: str                # e.g. "BUY CE"
    trading_symbol: str
    strike: float
    entry: float               # option premium (enter near this, limit order)
    stop_loss: float           # option premium
    target: float              # option premium
    exit_by: str
    lots: int
    lot_size: int
    risk_rupees: float
    reason: str
    status: str                # "TAKE" or "SKIP: <why>"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["time"] = self.time.isoformat()
        return d


def pick_strike(chain: pd.DataFrame, side: str, spot: float, delta_lo: float = 0.40, delta_hi: float = 0.65) -> pd.Series | None:
    """ATM / slightly ITM option with |delta| in range and a live price; falls back to nearest-to-ATM."""
    c = chain[(chain["side"] == side) & chain["ltp"].notna() & (chain["ltp"] > 0)].copy()
    if c.empty:
        return None
    c["dist"] = (c["strike"] - spot).abs()
    if c["delta"].notna().any():
        good = c[c["delta"].abs().between(delta_lo, delta_hi)]
        if not good.empty:
            return good.sort_values("dist").iloc[0]
    return c.sort_values("dist").iloc[0]


def make_card(b: Breakout, chain: pd.DataFrame, lot_size: int, cfg: dict, rr: float = 2.0) -> TradeCard | None:
    """Turn a breakout into a BUY CE / BUY PE card with premium stop/target and lot sizing."""
    from .risk import lots_for_risk

    side = "CE" if b.direction == "UP" else "PE"
    opt = pick_strike(chain, side, b.close)
    if opt is None:
        return None
    entry = float(opt["ltp"])
    delta = abs(float(opt["delta"])) if pd.notna(opt.get("delta")) else 0.5
    move = abs(b.close - b.stop_underlying)
    sl = max(0.05, round(entry - delta * move, 2))
    target = round(entry + rr * (entry - sl), 2)
    capital = cfg["capital"]
    r = cfg["risk"]
    budget = capital * r["risk_per_trade_pct"] / 100
    lots = max(1, lots_for_risk(capital, r["risk_per_trade_pct"], entry, sl, lot_size))
    status = "TAKE"
    risk_1 = (entry - sl) * lot_size
    size_note = ("" if risk_1 <= budget else
                 f" Note: 1 lot risks ₹{risk_1:,.0f}, more than your ₹{budget:,.0f} per-trade risk setting.")
    lvl = {"ORB": "opening range", "PDH": "previous day high", "PDL": "previous day low", "RANGE": "1-hour range"}[b.kind]
    reason = (f"{b.underlying} closed {b.close:,.2f} {'above' if b.direction == 'UP' else 'below'} the {lvl} "
              f"{b.level:,.2f} on the 5-min chart. Breakout fails if it goes back to {b.stop_underlying:,.2f}." + size_note)
    return TradeCard(
        time=b.time, underlying=b.underlying, action=f"BUY {side}", trading_symbol=str(opt["trading_symbol"]),
        strike=float(opt["strike"]), entry=entry, stop_loss=sl, target=target,
        exit_by=cfg["session"].get("square_off_by", "15:10"), lots=lots, lot_size=lot_size,
        risk_rupees=round((entry - sl) * lot_size * lots, 2), reason=reason, status=status,
    )
