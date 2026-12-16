"""The 5 advanced multi-indicator strategies (#19-#23). The originals fetched from 2010 and plotted from 2020."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .. import indicators as ind
from ..signals import crosses_above, crosses_below
from .base import BaseParams, Line, Panel, PlotSpec, Strategy
from .registry import register

HLC = ("high", "low", "close")
TEN_YEARS = 3653


def _macd_panel() -> Panel:
    return Panel("MACD", (Line("macd", "MACD", "grey", width=1.5), Line("signal", "SIGNAL", "skyblue", width=1.5)),
                 hist="hist")


@register
class ADXRSI(Strategy):
    """#19. Buy when ADX > 35, +DI < -DI and RSI < 50; sell when ADX > 35, +DI > -DI and RSI > 50."""

    name, title, category, original_file = "adx_rsi", "ADX + RSI", "advanced", "ADX_RSI.py"
    required_columns = HLC
    warmup_days = legacy_warmup_days = TEN_YEARS

    @dataclass(frozen=True)
    class Params(BaseParams):
        adx_n: int = 14
        rsi_n: int = 14
        adx_level: float = 35.0
        rsi_level: float = 50.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.adx(df, p.adx_n, legacy=p.legacy).assign(rsi=ind.rsi(df["close"], p.rsi_n, legacy=p.legacy))

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p = self.params
        strong = x["adx"] > p.adx_level
        buy = strong & (x["plus_di"] < x["minus_di"]) & (x["rsi"] < p.rsi_level)
        sell = strong & (x["plus_di"] > x["minus_di"]) & (x["rsi"] > p.rsi_level)
        return buy, sell

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(
            Panel(f"ADX {p.adx_n}", (Line("plus_di", "+DI", "#26a69a", width=1.5),
                                     Line("minus_di", "-DI", "#f44336", width=1.5),
                                     Line("adx", "ADX", "#2196f3", width=2.5)), hlines=(p.adx_level,)),
            Panel(f"RSI {p.rsi_n}", (Line("rsi", "RSI", "orange"),), hlines=(p.rsi_level,)),
        ))


@register
class BollingerKeltnerRSI(Strategy):
    """#20. When the band condition holds: buy if RSI < 30, sell if RSI > 70.

    ``mode="expansion"`` (default, as the original): Bollinger Bands outside the Keltner Channel. The original called
    this a squeeze, but a classic squeeze is the opposite, ``mode="squeeze"``: Bollinger Bands inside Keltner.
    """

    name, title, category, original_file = ("bb_kc_rsi", "Bollinger Bands + Keltner Channel + RSI", "advanced",
                                            "BollingerBands_KeltnerChannel_RSI.py")
    required_columns = HLC
    warmup_days = legacy_warmup_days = TEN_YEARS

    @dataclass(frozen=True)
    class Params(BaseParams):
        bb_n: int = 20
        bb_k: float = 2.0
        kc_n: int = 20
        kc_k: float = 2.0
        kc_atr_n: int = 10
        rsi_n: int = 14
        lower: float = 30.0
        upper: float = 70.0
        mode: str = "expansion"

    def _check_mode(self) -> None:
        if self.params.mode not in ("expansion", "squeeze"):
            raise ValueError("mode must be 'expansion' or 'squeeze'")

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        self._check_mode()
        bb = ind.bollinger(df["close"], p.bb_n, p.bb_k).add_prefix("bb_")
        kc = ind.keltner(df, p.kc_n, p.kc_k, p.kc_atr_n, legacy=p.legacy).add_prefix("kc_")
        return pd.concat([bb, kc], axis=1).assign(rsi=ind.rsi(df["close"], p.rsi_n, legacy=p.legacy))

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p = self.params
        if p.mode == "squeeze":
            band = (x["bb_lower"] > x["kc_lower"]) & (x["bb_upper"] < x["kc_upper"])
        else:
            band = (x["bb_lower"] < x["kc_lower"]) & (x["bb_upper"] > x["kc_upper"])
        return band & (x["rsi"] < p.lower), band & (x["rsi"] > p.upper)

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(
            overlays=(Line("bb_upper", "UPPER BB", "black", "--", 1.3),
                      Line("bb_lower", "LOWER BB", "black", "--", 1.3),
                      Line("kc_upper", "KC UPPER", "#ef5350", ":", 1.3),
                      Line("kc_lower", "KC LOWER", "#26a69a", ":", 1.3)),
            panels=(Panel(f"RSI {p.rsi_n}", (Line("rsi", "RSI", "orange"),), hlines=(p.lower, p.upper)),))


@register
class BollingerStochastic(Strategy):
    """#21. Buy when %K and %D both cross below 30 and the close is below the lower band; sell when both cross
    above 70 and the close is above the upper band.

    ``legacy=True`` reproduces two original bugs: the "lower band" is really the middle band (SMA 20), because the
    caller unpacked ``upper, middle, lower`` from a function returning ``upper, lower, middle``; and the last bar is
    forced to a sell. By default the real lower band is used and an open position at the end is the backtester's
    business (it is marked to market and reported as an open trade).
    """

    name, title, category, original_file = ("bb_stoch", "Bollinger Bands + Stochastic", "advanced",
                                            "BollingerBands_Stochastic.py")
    required_columns = HLC
    warmup_days = legacy_warmup_days = TEN_YEARS

    @dataclass(frozen=True)
    class Params(BaseParams):
        bb_n: int = 20
        bb_k: float = 2.0
        k: int = 14
        d: int = 3
        lower: float = 30.0
        upper: float = 70.0

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        bb = ind.bollinger(df["close"], p.bb_n, p.bb_k)
        return pd.concat([bb, ind.stoch(df, p.k, smooth_k=1, d=p.d)], axis=1)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p, c, k, d = self.params, df["close"], x["k"], x["d"]
        lower_band = x["middle"] if self.legacy else x["lower"]
        buy = crosses_below(k, p.lower) & crosses_below(d, p.lower) & (c < lower_band)
        sell = crosses_above(k, p.upper) & crosses_above(d, p.upper) & (c > x["upper"])
        return buy, sell

    def finalize(self, signals: pd.Series) -> pd.Series:
        if self.legacy and len(signals):
            signals = signals.copy()
            signals.iloc[-1] = -1
        return signals

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(
            overlays=(Line("upper", "UPPER BB", "black", "--", 1.5), Line("middle", "MIDDLE BB", "grey", "-", 1.2),
                      Line("lower", "LOWER BB", "black", "--", 1.5)),
            panels=(Panel("STOCHASTIC", (Line("k", "%K", "deepskyblue"), Line("d", "%D", "orange")),
                          hlines=(p.lower, p.upper)),))


@register
class StochasticMACD(Strategy):
    """#22. Buy when %K and %D are below 30 and MACD and its signal are below -threshold; sell when %K and %D are
    above 70 and MACD and signal are above +threshold, only once a buy has happened.

    The fixed +/-2 threshold depends on the price level. ``normalize=True`` measures MACD in percent of the close
    instead, so ``threshold`` becomes a percentage (e.g. 1.0) that works across price scales.
    """

    name, title, category, original_file = "stoch_macd", "Stochastic + MACD", "advanced", "Stochastics_MACD.py"
    required_columns = HLC
    warmup_days = legacy_warmup_days = TEN_YEARS
    sell_requires_long = True

    @dataclass(frozen=True)
    class Params(BaseParams):
        k: int = 14
        d: int = 3
        lower: float = 30.0
        upper: float = 70.0
        fast: int = 12
        slow: int = 26
        signal: int = 9
        threshold: float = 2.0
        normalize: bool = False

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        m = ind.macd(df["close"], p.fast, p.slow, p.signal)
        if p.normalize:
            m = m.mul(100.0 / df["close"], axis=0)
        return pd.concat([ind.stoch(df, p.k, smooth_k=1, d=p.d), m], axis=1)

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p = self.params
        t = p.threshold
        buy = (x["k"] < p.lower) & (x["d"] < p.lower) & (x["macd"] < -t) & (x["signal"] < -t)
        sell = (x["k"] > p.upper) & (x["d"] > p.upper) & (x["macd"] > t) & (x["signal"] > t)
        return buy, sell

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(
            Panel("STOCHASTIC", (Line("k", "%K", "deepskyblue"), Line("d", "%D", "orange")), hlines=(p.lower, p.upper)),
            _macd_panel(),
        ))


@register
class WilliamsRMACD(Strategy):
    """#23. Buy when %R crosses below -50 while MACD > signal; sell when %R crosses above -50 while MACD < signal."""

    name, title, category, original_file = "williams_r_macd", "Williams %R + MACD", "advanced", "Williams%R_MACD.py"
    required_columns = HLC
    warmup_days = legacy_warmup_days = TEN_YEARS

    @dataclass(frozen=True)
    class Params(BaseParams):
        n: int = 14
        level: float = -50.0
        fast: int = 12
        slow: int = 26
        signal: int = 9

    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.params
        return ind.macd(df["close"], p.fast, p.slow, p.signal).assign(williams_r=ind.williams_r(df, p.n))

    def rules(self, df: pd.DataFrame, x: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        p, wr = self.params, x["williams_r"]
        return (crosses_below(wr, p.level) & (x["macd"] > x["signal"]),
                crosses_above(wr, p.level) & (x["macd"] < x["signal"]))

    def plot_spec(self) -> PlotSpec:
        p = self.params
        return PlotSpec(panels=(
            Panel(f"WILLIAMS %R {p.n}", (Line("williams_r", "%R", "#2196f3"),), hlines=(p.level,)),
            _macd_panel(),
        ))
