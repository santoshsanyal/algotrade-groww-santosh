"""The 2 overlap strategies (#17-#18)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .. import indicators as ind
from ..signals import crosses_above, crosses_below
from .base import BaseParams, Line, PlotSpec, Strategy
from .registry import register


@register
class SMACrossover(Strategy):
    """#17. Long while SMA 20 is above SMA 50 (first bar of each state only)."""

    name, title, category, original_file = "sma", "Simple Moving Average", "overlap", "Simple_Moving_Average.py"

    @dataclass(frozen=True)
    class Params(BaseParams):
        fast: int = 20
        slow: int = 50

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return pd.DataFrame({"sma_fast": ind.sma(df["close"], p.fast), "sma_slow": ind.sma(df["close"], p.slow)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return x["sma_fast"] > x["sma_slow"], x["sma_slow"] > x["sma_fast"]

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(overlays=(Line("sma_fast", f"SMA {p.fast}", "#ff9800", "--", 1.8),
                                  Line("sma_slow", f"SMA {p.slow}", "#2196f3", "--", 1.8)))


@register
class SuperTrendStrategy(Strategy):
    """#18. Buy when the close crosses above the SuperTrend line, sell when it crosses below."""

    name, title, category, original_file = "supertrend", "SuperTrend", "overlap", "SuperTrend.py"
    required_columns = ("high", "low", "close")

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 10
        multiplier: float = 3.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        st = ind.supertrend(df, p.n, p.multiplier, legacy=p.legacy)
        up = st["direction"] > 0
        down = ~up & st["direction"].notna()
        return st.assign(st_up=st["supertrend"].where(up), st_down=st["supertrend"].where(down))

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        c = df["close"]
        return crosses_above(c, x["supertrend"]), crosses_below(c, x["supertrend"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(overlays=(Line("st_up", "ST UPTREND", "green", "-", 2.0),
                                  Line("st_down", "ST DOWNTREND", "r", "-", 2.0)))
