"""The 11 momentum strategies (#1-#11 in the catalogue)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .. import indicators as ind
from ..signals import crosses_above, crosses_below, held
from .base import BaseParams, Line, Panel, PlotSpec, Strategy
from .registry import register

HLC = ("high", "low", "close")


@register
class AwesomeOscillator(Strategy):
    """#1. Buy when AO crosses above 0, sell when it crosses below 0."""

    name, title, category, original_file = "ao", "Awesome Oscillator", "momentum", "Awesome_Oscillator.py"
    required_columns = HLC

    @dataclass(frozen=True)
    class Params(BaseParams):
        fast: int = 5
        slow: int = 34

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return pd.DataFrame({"ao": ind.ao(df, p.fast, p.slow, legacy=p.legacy)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_above(x["ao"], 0), crosses_below(x["ao"], 0)

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel("AWESOME OSCILLATOR", hist="ao", hist_colors="change", hlines=(0,)),))


@register
class CommodityChannelIndex(Strategy):
    """#2. Buy when CCI crosses below -150, sell when it crosses above +150."""

    name, title, category, original_file = "cci", "Commodity Channel Index", "momentum", "Commodity_Channel_Index.py"
    required_columns = HLC

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 20
        lower: float = -150.0
        upper: float = 150.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame({"cci": ind.cci(df, self.params.n)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_below(x["cci"], self.params.lower), crosses_above(x["cci"], self.params.upper)

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(Panel(f"CCI {p.n}", (Line("cci", "CCI", "#2196f3"),), hlines=(p.lower, p.upper)),))


@register
class CoppockCurve(Strategy):
    """#3. Buy when the curve was below 0 for 4 bars and turns above 0; sell on the mirror."""

    name, title, category, original_file = "coppock", "Coppock Curve", "momentum", "Coppock_Curve.py"

    @dataclass(frozen=True)
    class Params(BaseParams):
        roc_long: int = 14
        roc_short: int = 11
        wma_n: int = 10
        bars: int = 4

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return pd.DataFrame({"coppock": ind.coppock(df["close"], p.roc_long, p.roc_short, p.wma_n)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        cc, k = x["coppock"], self.params.bars
        return held(cc, k, below=0) & (cc > 0), held(cc, k, above=0) & (cc < 0)

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel("COPPOCK CURVE", hist="coppock", hlines=(0,)),))


@register
class DisparityIndex(Strategy):
    """#4. Same 4-bar turn rule as Coppock, on the Disparity Index."""

    name, title, category, original_file = "disparity", "Disparity Index", "momentum", "Disparity_Index.py"

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 14
        bars: int = 4

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame({"disparity": ind.disparity(df["close"], self.params.n)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        di, k = x["disparity"], self.params.bars
        return held(di, k, below=0) & (di > 0), held(di, k, above=0) & (di < 0)

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel(f"DISPARITY INDEX {self.params.n}", hist="disparity", hlines=(0,)),))


@register
class KnowSureThing(Strategy):
    """#5. Buy when KST crosses above its signal line, sell when it crosses below."""

    name, title, category, original_file = "kst", "Know Sure Thing", "momentum", "Know_Sure_Thing.py"
    legacy_warmup_days = 365

    @dataclass(frozen=True)
    class Params(BaseParams):
        rocs: tuple[int, ...] = (10, 15, 20, 30)
        smas: tuple[int, ...] = (10, 10, 10, 15)
        signal: int = 9

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.kst(df["close"], tuple(p.rocs), tuple(p.smas), p.signal)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_above(x["kst"], x["signal"]), crosses_below(x["kst"], x["signal"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel("KST", (Line("kst", "KST", "#2196f3"), Line("signal", "SIGNAL", "#ff9800"))),))


@register
class MACDStrategy(Strategy):
    """#6. Long while MACD is above its signal line (first bar of each state only)."""

    name, title, category, original_file = "macd", "MACD", "momentum", "MACD.py"

    @dataclass(frozen=True)
    class Params(BaseParams):
        fast: int = 12
        slow: int = 26
        signal: int = 9

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.macd(df["close"], p.fast, p.slow, p.signal)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return x["macd"] > x["signal"], x["macd"] < x["signal"]

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel("MACD", (Line("macd", "MACD", "grey", width=1.5),
                                               Line("signal", "SIGNAL", "skyblue", width=1.5)), hist="hist"),))


@register
class RSIStrategy(Strategy):
    """#7. Buy when RSI(14) crosses below 30, sell when it crosses above 70."""

    name, title, category, original_file = "rsi", "Relative Strength Index", "momentum", "RSI.py"

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 14
        lower: float = 30.0
        upper: float = 70.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame({"rsi": ind.rsi(df["close"], self.params.n, legacy=self.legacy)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_below(x["rsi"], self.params.lower), crosses_above(x["rsi"], self.params.upper)

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(Panel(f"RSI {p.n}", (Line("rsi", "RSI", "orange"),), hlines=(p.lower, p.upper)),))


@register
class RelativeVigorIndex(Strategy):
    """#8. Buy when RVI crosses above its signal line, sell when it crosses below."""

    name, title, category, original_file = "rvi", "Relative Vigor Index", "momentum", "Relative_Vigor_Index.py"
    required_columns = ("open", "high", "low", "close")
    legacy_warmup_days = 365

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 10

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return ind.rvi(df, self.params.n, legacy=self.legacy)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_above(x["rvi"], x["signal"]), crosses_below(x["rvi"], x["signal"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel("RVI", (Line("rvi", "RVI", "#2196f3"), Line("signal", "SIGNAL", "#ff9800"))),))


@register
class StochasticOscillator(Strategy):
    """#9. Buy when slow %K and %D are both below 20 and %K < %D; sell when both are above 80 and %K > %D."""

    name, title, category, original_file = "stoch", "Stochastic Oscillator", "momentum", "Stochastic_Oscillator.py"
    required_columns = HLC

    @dataclass(frozen=True)
    class Params(BaseParams):
        k: int = 14
        smooth_k: int = 3
        d: int = 3
        lower: float = 20.0
        upper: float = 80.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.stoch(df, p.k, p.smooth_k, p.d)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p, k, d = self.params, x["k"], x["d"]
        return (k < p.lower) & (d < p.lower) & (k < d), (k > p.upper) & (d > p.upper) & (k > d)

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(Panel("STOCHASTIC", (Line("k", "%K", "deepskyblue"), Line("d", "%D", "orange")),
                                      hlines=(p.lower, p.upper)),))


@register
class TrueStrengthIndex(Strategy):
    """#10. Buy when TSI crosses above its signal line, sell when it crosses below."""

    name, title, category, original_file = "tsi", "True Strength Index", "momentum", "True_Strength_Index.py"
    legacy_warmup_days = 365

    @dataclass(frozen=True)
    class Params(BaseParams):
        long: int = 25
        short: int = 13
        signal: int = 12

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.tsi(df["close"], p.long, p.short, p.signal)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_above(x["tsi"], x["signal"]), crosses_below(x["tsi"], x["signal"])

    def plot_spec(self) -> PlotSpec:
        return PlotSpec(panels=(Panel("TSI", (Line("tsi", "TSI", "orange"), Line("signal", "SIGNAL", "#2196f3")),
                                      hlines=(0,)),))


@register
class WilliamsR(Strategy):
    """#11. Buy when %R crosses below -80, sell when it crosses above -20."""

    name, title, category, original_file = "williams_r", "Williams %R", "momentum", "Williams_%R.py"
    required_columns = HLC

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 14
        lower: float = -80.0
        upper: float = -20.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame({"williams_r": ind.williams_r(df, self.params.n)})

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        return crosses_below(x["williams_r"], self.params.lower), crosses_above(x["williams_r"], self.params.upper)

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(Panel(f"WILLIAMS %R {p.n}", (Line("williams_r", "%R", "#2196f3"),),
                                      hlines=(p.lower, p.upper)),))
