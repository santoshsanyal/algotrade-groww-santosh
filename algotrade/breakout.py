"""Breakout signals (guidance only; nothing here places orders).

A breakout fires on a *closed* 5-minute candle of the underlying when the close moves
beyond a key level by a small ATR buffer:

- ORB   : the 09:15–09:30 opening range high / low (active from 09:30)
- PDH/PDL: previous day's high / low
- RANGE : high / low of the last N candles when that range is tight (consolidation)

A fast move (MOVE) fires on the live price itself, without waiting for a candle to close, when the price is a
set percentage away from the previous day's close (for example 3%, 5% and 7% for stocks, 1% and 2% for indices).
Each step fires once per day per direction; a gap that is already past a step fires at 09:30.

Upside breakout -> BUY CE.  Downside breakout -> BUY PE.
Each level fires at most once per day per direction.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time

import pandas as pd

from . import indicators as ind
from .timeutil import IST


MOVE_DEFAULTS = {"enabled": True, "stock_steps": [3, 5, 7], "index_steps": [1, 2]}


def move_steps(cfg: dict, is_index: bool) -> tuple:
    """The fast-move steps (% from yesterday's close) for an index or a stock, from config.yaml's momentum section."""
    mv = {**MOVE_DEFAULTS, **((cfg or {}).get("momentum") or {})}
    if not mv.get("enabled", True):
        return ()
    return tuple(sorted(float(x) for x in mv["index_steps" if is_index else "stock_steps"] if float(x) > 0))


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
    pct: float | None = None  # MOVE only: % from the previous close
    ref: float | None = None  # MOVE only: the previous close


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
    prev_close: float | None = None
    move_steps: tuple = ()                       # % from the previous close that raise a fast-move alert
    _fired: dict = field(default_factory=dict)   # (date, kind, direction) -> True
    _move_hit: dict = field(default_factory=dict)   # (date, direction) -> highest step already alerted

    def _once(self, d: date, kind: str, direction: str) -> bool:
        key = (d, kind, direction)
        if key in self._fired:
            return False
        self._fired[key] = True
        return True

    def check(self, candles: pd.DataFrame) -> list[Breakout]:
        """candles: closed 5-min candles with columns time, open, high, low, close (oldest first)."""
        if len(candles) < 3:
            return []
        df = candles.reset_index(drop=True)
        times = pd.DatetimeIndex(ist_times(df["time"]))
        return self.check_arrays(times, df["high"].to_numpy(float), df["low"].to_numpy(float),
                                 df["close"].to_numpy(float))

    def check_arrays(self, times: pd.DatetimeIndex, high, low, close) -> list[Breakout]:
        """The same check on plain arrays (IST times, oldest first). Fast enough to replay months of past days."""
        p = self.params
        n = len(times)
        if n < 3:
            return []
        last_t = times[-1]
        bar_close_time = (last_t + pd.Timedelta(minutes=5)).time()
        if not (p.first_signal_after <= bar_close_time <= p.no_signal_after):
            return []
        a = _last_atr(high, low, close, p.atr_period)
        if not a or math.isnan(a):
            return []
        k0 = int(times.searchsorted(last_t.normalize()))       # first candle of the latest day
        c, prev_c = float(close[-1]), float(close[-2])
        buf = p.buffer_atr * a
        d = last_t.date()
        out: list[Breakout] = []

        def up(kind, level):
            if level is not None and c > level + buf and prev_c <= level + buf and self._once(d, kind, "UP"):
                out.append(Breakout(last_t.to_pydatetime(), self.underlying, "UP", kind, level, c, a, level - p.stop_atr * a))

        def down(kind, level):
            if level is not None and c < level - buf and prev_c >= level - buf and self._once(d, kind, "DOWN"):
                out.append(Breakout(last_t.to_pydatetime(), self.underlying, "DOWN", kind, level, c, a, level + p.stop_atr * a))

        # the opening range needs the day's first candles (09:15 onwards); without them it would be the range of
        # whatever came first after a late start, so it is skipped
        first = times[k0]
        if first.time() <= p.session_open:
            m = times[k0:] < first + pd.Timedelta(minutes=p.orb_minutes)
            up("ORB", float(high[k0:][m].max()))
            down("ORB", float(low[k0:][m].min()))
        up("PDH", self.prev_day_high)
        down("PDL", self.prev_day_low)

        lo_i = max(k0, n - 1 - p.range_bars)
        if n - 1 - lo_i == p.range_bars:                     # the hour before this candle, all from today
            hi, lo = float(high[lo_i:n - 1].max()), float(low[lo_i:n - 1].min())
            if hi - lo <= p.range_max_atr * a:
                up("RANGE", hi)
                down("RANGE", lo)
        return out


    # ---- fast moves (on the live price) ---------------------------------------------------------
    def new_move_step(self, t: datetime, price: float) -> tuple[str, float] | None:
        """The fast-move step the price has just reached, as (direction, step %), or None. Cheap enough to call on
        every tick: it only compares the price with the previous close. A step counts once per day and direction,
        and only from 09:30 to 14:45 (a gap that is already past a step fires at the first tick after 09:30)."""
        p = self.params
        if not self.move_steps or not self.prev_close or not price > 0:
            return None
        if not (p.first_signal_after <= t.time() <= p.no_signal_after):
            return None
        pct = (price / self.prev_close - 1) * 100
        reached = [s for s in self.move_steps if abs(pct) >= s]
        if not reached:
            return None
        direction, step = ("UP" if pct > 0 else "DOWN"), max(reached)
        key = (t.date(), direction)
        if step <= self._move_hit.get(key, 0):
            return None
        self._move_hit[key] = step
        return direction, step

    def move_breakout(self, t: datetime, price: float, direction: str, step: float, high, low, close) -> Breakout:
        """The alert for a fast move. high/low/close: today's 5-minute candles so far, the forming one included.
        The move fails if the price gets back past the last 15 minutes' low (high for a fall), kept between 0.5 and
        2 ATRs from the price so the stop is neither inside the noise nor far away."""
        a = _last_atr(high, low, close, self.params.atr_period) if len(close) >= 2 else float("nan")
        if not a or math.isnan(a):
            a = price * 0.004
        if direction == "UP":
            swing = float(min(low[-3:])) if len(low) else price - a
            stop = min(max(swing, price - 2 * a), price - 0.5 * a)
        else:
            swing = float(max(high[-3:])) if len(high) else price + a
            stop = max(min(swing, price + 2 * a), price + 0.5 * a)
        sign = 1 if direction == "UP" else -1
        return Breakout(t, self.underlying, direction, "MOVE", self.prev_close * (1 + sign * step / 100), price, a,
                        stop, pct=(price / self.prev_close - 1) * 100, ref=self.prev_close)

    def remember(self, d: date, kind: str, direction: str, level: float | None) -> None:
        """Mark an alert that was already given today (after a restart, so it doesn't fire twice)."""
        if kind != "MOVE":
            self._fired[(d, kind, direction)] = True
            return
        if not self.prev_close or not level or not self.move_steps:
            return
        moved = abs(level / self.prev_close - 1) * 100
        done = [s for s in self.move_steps if s <= moved + 0.01]
        if done:
            self._move_hit[(d, direction)] = max(self._move_hit.get((d, direction), 0), max(done))

    def check_move_arrays(self, times: pd.DatetimeIndex, high, low, close) -> list[Breakout]:
        """The fast-move check on closed 5-minute candles (the alert test replays past days with it; live, the
        collector checks every price as it arrives, so it fires sooner)."""
        if not len(times):
            return []
        t = (times[-1] + pd.Timedelta(minutes=5)).to_pydatetime()
        hit = self.new_move_step(t, float(close[-1]))
        if not hit:
            return []
        k0 = int(times.searchsorted(times[-1].normalize()))
        b = self.move_breakout(times[-1].to_pydatetime(), float(close[-1]), hit[0], hit[1],
                               high[k0:], low[k0:], close[k0:])
        return [b]


def _last_atr(high, low, close, n: int) -> float:
    """Latest ATR (Wilder smoothing, the same as indicators.atr: ewm alpha=1/n, adjust=False)."""
    alpha = 1.0 / n
    a = float(high[0] - low[0])
    for i in range(1, len(close)):
        pc = close[i - 1]
        tr = max(high[i] - low[i], abs(high[i] - pc), abs(low[i] - pc))
        a += alpha * (tr - a)
    return a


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
    kind: str = ""             # ORB / PDH / PDL / RANGE / MOVE
    level: float | None = None # the level broken (MOVE: yesterday's close +/- the step)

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
    if b.kind == "MOVE":
        reason = (f"Fast move: {b.underlying} is {'up' if b.direction == 'UP' else 'down'} {abs(b.pct or 0):.1f}% today "
                  f"at {b.close:,.2f} (yesterday's close {b.ref or 0:,.2f}). The move fails if it goes back to "
                  f"{b.stop_underlying:,.2f}, the last 15 minutes' {'low' if b.direction == 'UP' else 'high'}. Buying after "
                  f"a big move is riskier: keep to the stop and the size shown." + size_note)
    else:
        lvl = {"ORB": "opening range", "PDH": "previous day high", "PDL": "previous day low", "RANGE": "1-hour range"}[b.kind]
        reason = (f"{b.underlying} closed {b.close:,.2f} {'above' if b.direction == 'UP' else 'below'} the {lvl} "
                  f"{b.level:,.2f} on the 5-min chart. Breakout fails if it goes back to {b.stop_underlying:,.2f}." + size_note)
    return TradeCard(
        time=b.time, underlying=b.underlying, action=f"BUY {side}", trading_symbol=str(opt["trading_symbol"]),
        strike=float(opt["strike"]), entry=entry, stop_loss=sl, target=target,
        exit_by=cfg["session"].get("square_off_by", "15:10"), lots=lots, lot_size=lot_size,
        risk_rupees=round((entry - sl) * lot_size * lots, 2), reason=reason, status=status, kind=b.kind,
        level=round(float(b.level), 2),
    )
