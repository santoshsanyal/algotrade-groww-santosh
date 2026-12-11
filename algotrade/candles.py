"""Build OHLC candles from ticks, and normalise Groww historical candles."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from .timeutil import IST


@dataclass
class Candle:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    ticks: int = 1


@dataclass
class CandleBuilder:
    minutes: int = 1
    current: Candle | None = None
    done: list[Candle] = field(default_factory=list)

    def _bucket(self, ts: datetime) -> datetime:
        m = (ts.hour * 60 + ts.minute) // self.minutes * self.minutes
        return ts.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)

    def add(self, ts: datetime, price: float) -> Candle | None:
        """Add a tick. Returns a candle when one closes. A late tick for an earlier candle is ignored."""
        b = self._bucket(ts)
        closed = None
        if self.current is not None and b < self.current.start:
            return None
        if self.current is None or b > self.current.start:
            if self.current is not None:
                closed = self.current
                self.done.append(closed)
            self.current = Candle(b, price, price, price, price)
        else:
            c = self.current
            c.high, c.low, c.close = max(c.high, price), min(c.low, price), price
            c.ticks += 1
        return closed

    def frame(self) -> pd.DataFrame:
        rows = [c.__dict__ for c in self.done + ([self.current] if self.current else [])]
        return pd.DataFrame(rows, columns=["start", "open", "high", "low", "close", "ticks"])


def ts_from_millis(ms: int | float) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(IST)


def historical_to_frame(resp: dict, need_open: bool = False) -> pd.DataFrame:
    """Groww get_historical_candles -> DataFrame. Candles arrive as lists
    [timestamp, open, high, low, close, volume, (oi)]; timestamp may be epoch s/ms or a string.
    A missing open is estimated (see clean_ohlc); need_open=True drops those candles instead."""
    cols = ["time", "open", "high", "low", "close", "volume", "oi"]
    raw = resp.get("candles") or []
    rows = [list(c) + [None] * (7 - len(c)) for c in raw]
    df = pd.DataFrame(rows, columns=cols)
    if df.empty:
        return df
    for c in cols[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["time"])
    t = df["time"]
    if pd.api.types.is_numeric_dtype(t):
        unit = "ms" if t.max() > 1e11 else "s"
        df["time"] = pd.to_datetime(t, unit=unit, utc=True).dt.tz_convert(IST)
    else:
        parsed = pd.to_datetime(t, errors="coerce")
        df["time"] = parsed.dt.tz_localize(IST) if parsed.dt.tz is None else parsed.dt.tz_convert(IST)
    return clean_ohlc(df.dropna(subset=["time"]), need_open=need_open)


def clean_ohlc(df: pd.DataFrame, need_open: bool = False) -> pd.DataFrame:
    """Make candles usable.

    A candle is dropped only if its high, low or close is missing or not positive (Groww can send a 0-price
    placeholder candle). A missing open is filled in instead: Groww's get_historical_candles leaves the open blank on
    every past daily candle (and on the first hourly candle of each session), so dropping those candles threw away
    most of the history. The estimate is the previous candle's close, kept inside the candle's high-low range (right
    whenever the day didn't gap beyond its own range). Column `open_est` is True for estimated opens, so candle
    patterns that need the real open can skip them. need_open=True drops candles without a real open instead.
    High/low are made consistent with open/close."""
    if df.empty:
        return df
    px = ["open", "high", "low", "close"]
    df = df.copy()
    for c in px:
        df[c] = pd.to_numeric(df[c], errors="coerce")
        df[c] = df[c].where(df[c] > 0)          # 0 or negative = missing
    df = df.dropna(subset=["open", "high", "low", "close"] if need_open else ["high", "low", "close"])
    if need_open and "open_est" in df:
        df = df[~df["open_est"].fillna(False).astype(bool)]
    if "time" in df and not df["time"].is_monotonic_increasing:
        df = df.sort_values("time", kind="mergesort")
    df = df.reset_index(drop=True)
    if df.empty:
        return df.assign(open_est=pd.Series(dtype=bool))
    known = df["open_est"].fillna(False).astype(bool) if "open_est" in df else pd.Series(False, index=df.index)
    est = df["open"].isna() | known
    lo, hi = df[["low", "high", "close"]].min(axis=1), df[["low", "high", "close"]].max(axis=1)
    guess = df["close"].shift(1).fillna(df["close"]).clip(lower=lo, upper=hi)
    df["open"] = df["open"].fillna(guess)
    df["open_est"] = est
    df["high"] = df[px].max(axis=1)
    df["low"] = df[px].min(axis=1)
    return df
