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
        """Add a tick. Returns a candle when one closes."""
        b = self._bucket(ts)
        closed = None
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


def historical_to_frame(resp: dict) -> pd.DataFrame:
    """Groww get_historical_candles -> DataFrame. Candles arrive as lists
    [timestamp, open, high, low, close, volume, (oi)]; timestamp may be epoch s/ms or a string."""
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
        df["time"] = pd.to_datetime(t).dt.tz_localize(IST) if pd.to_datetime(t).dt.tz is None else pd.to_datetime(t)
    return df
