"""The 3 trend strategies (#12-#14)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .. import indicators as ind
from ..signals import crosses_above
from .base import BaseParams, Line, Panel, PlotSpec, Strategy
from .registry import register

HLC = ("high", "low", "close")


@register
class ADXStrategy(Strategy):
    """#12. When ADX crosses above 25: buy if +DI > -DI, sell if -DI > +DI.

    The catalogue row for this file was cut off; this is the original ADX script's rule.
    """

    name, title, category, original_file = "adx", "Average Directional Index", "trend", "ADX.py"
    required_columns = HLC

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 14
        level: float = 25.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return ind.adx(df, self.params.n, legacy=self.legacy)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        rising = crosses_above(x["adx"], self.params.level)
        return rising & (x["plus_di"] > x["minus_di"]), rising & (x["minus_di"] > x["plus_di"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel(f"ADX {self.params.n}", (
            Line("plus_di", "+DI", "#26a69a", width=1.5), Line("minus_di", "-DI", "#f44336", width=1.5),
            Line("adx", "ADX", "#2196f3", width=2.5)), hlines=(self.params.level,)),))


@register
class AroonStrategy(Strategy):
    """#13. Buy when Aroon Up >= 70 and Down <= 30; sell when Up <= 30 and Down >= 70."""

    name, title, category, original_file = "aroon", "Aroon", "trend", "Aroon.py"
    required_columns = ("high", "low", "close")

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 25
        strong: float = 70.0
        weak: float = 30.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return ind.aroon(df, self.params.n)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p, up, down = self.params, x["aroon_up"], x["aroon_down"]
        return (up >= p.strong) & (down <= p.weak), (up <= p.weak) & (down >= p.strong)

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(Panel(f"AROON {p.n}", (Line("aroon_up", "AROON UP", "#26a69a"),
                                                         Line("aroon_down", "AROON DOWN", "#ef5350")),
                                      hlines=(p.weak, p.strong)),))


@register
class ChoppinessIndexStrategy(Strategy):
    """#14. While the Choppiness Index is below 38.2 (trending): buy when MACD > signal, sell when MACD < signal."""

    name, title, category, original_file = "choppiness", "Choppiness Index", "trend", "Choppiness_Index.py"
    required_columns = HLC
    default_symbol = "TSLA"

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 14
        level: float = 38.2
        fast: int = 12
        slow: int = 26
        signal: int = 9

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        m = ind.macd(df["close"], p.fast, p.slow, p.signal)
        return m.assign(chop=ind.choppiness(df, p.n))

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        trending = x["chop"] < self.params.level
        return trending & (x["macd"] > x["signal"]), trending & (x["macd"] < x["signal"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(
            Panel(f"CHOPPINESS INDEX {self.params.n}", (Line("chop", "CI", "#ff9800"),), hlines=(self.params.level,)),
            Panel("MACD", (Line("macd", "MACD", "grey", width=1.5), Line("signal", "SIGNAL", "skyblue", width=1.5)),
                  hist="hist"),
        ))

