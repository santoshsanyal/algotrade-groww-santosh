"""The 2 volatility strategies (#15-#16)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .. import indicators as ind
from ..signals import crosses_above, crosses_below
from .base import BaseParams, Line, PlotSpec, Strategy
from .registry import register


@register
class BollingerBandsStrategy(Strategy):
    """#15. Buy when the close crosses below the lower band, sell when it crosses above the upper band."""

    name, title, category, original_file = "bollinger", "Bollinger Bands", "volatility", "Bollinger_Bands.py"

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 20
        k: float = 2.0
        ddof: int = 1

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.bollinger(df["close"], p.n, p.k, p.ddof)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        c = df["close"]
        return crosses_below(c, x["lower"]), crosses_above(c, x["upper"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(overlays=(Line("upper", "UPPER BB", "black", "--", 1.5),
                                  Line("middle", "MIDDLE BB", "grey", "-", 1.2),
                                  Line("lower", "LOWER BB", "black", "--", 1.5)))


@register
class KeltnerChannelStrategy(Strategy):
    """#16. Buy one bar after a close below the lower channel when the next close is higher; sell one bar after a
    close above the upper channel when the next close is lower.

    The original decided on bar i using bar i+1's close (look-ahead) and crashed on the last bar. Here the signal
    fires on bar i+1, when that close is known. ``legacy=True`` reproduces the original bands (``ewm(com=20)``) and
    its look-ahead, for comparison only.
    """

    name, title, category, original_file = "keltner", "Keltner Channel", "volatility", "Keltner_Channel.py"
    required_columns = ("high", "low", "close")

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 20
        k: float = 2.0
        atr_n: int = 10

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.keltner(df, p.n, p.k, p.atr_n, legacy=p.legacy)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        c = df["close"]
        if self.legacy:  # look-ahead, as in the original: uses tomorrow's close
            nxt = c.shift(-1)
            return (c < x["lower"]) & (nxt > c), (c > x["upper"]) & (nxt < c)
        prev_c = c.shift(1)
        return (prev_c < x["lower"].shift(1)) & (c > prev_c), (prev_c > x["upper"].shift(1)) & (c < prev_c)

    def plot_spec(self) -> PlotSpec:
        n = self.params.n
        return PlotSpec(overlays=(Line("upper", f"KC UPPER {n}", "#ef5350", "--", 1.5),
                                  Line("middle", f"KC MIDDLE {n}", "grey", "-", 1.2),
                                  Line("lower", f"KC LOWER {n}", "#26a69a", "--", 1.5)))

