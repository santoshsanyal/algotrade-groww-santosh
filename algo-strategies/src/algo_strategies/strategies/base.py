"""The Strategy base class and the plot description each strategy carries."""

from __future__ import annotations

import dataclasses
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

import pandas as pd

from ..signals import state_machine


@dataclass(frozen=True)
class Line:
    """One line on a chart panel: ``column`` of the indicator frame."""

    column: str
    label: str = ""
    color: str | None = None
    style: str = "-"
    width: float = 1.8


@dataclass(frozen=True)
class Panel:
    """An indicator panel under the price chart: lines, dashed threshold lines and an optional histogram."""

    title: str
    lines: tuple[Line, ...] = ()
    hlines: tuple[float, ...] = ()
    hist: str | None = None
    hist_colors: str = "sign"  # "sign": green >= 0, red < 0; "change": green when rising, red when falling


@dataclass(frozen=True)
class PlotSpec:
    """Lines drawn over the price (``overlays``) and the panels drawn below it."""

    overlays: tuple[Line, ...] = ()
    panels: tuple[Panel, ...] = ()


@dataclass(frozen=True)
class BaseParams:
    """Every strategy's parameters include ``legacy``: reproduce the original script's quirks."""

    legacy: bool = False


@dataclass
class StrategyOutput:
    """Signals (+1 buy, -1 sell, 0) and the indicator frame, both from ``start`` on, plus the raw conditions."""

    signals: pd.Series
    indicators: pd.DataFrame
    buy: pd.Series
    sell: pd.Series


class Strategy(ABC):
    """A trading strategy: indicators (``compute``), entry/exit conditions (``rules``) and the shared state machine.

    Subclasses set the class attributes and a nested frozen dataclass ``Params(BaseParams)`` with the defaults.
    ``generate_signals(df)`` returns a Series of {1, -1, 0} on ``df``'s index.
    """

    name: ClassVar[str]
    title: ClassVar[str]
    category: ClassVar[str]
    original_file: ClassVar[str]
    Params: ClassVar[type[BaseParams]] = BaseParams
    required_columns: ClassVar[tuple[str, ...]] = ("close",)
    default_symbol: ClassVar[str] = "AAPL"
    warmup_days: ClassVar[int] = 365  # history fetched before ``start`` so indicators are ready on day one
    legacy_warmup_days: ClassVar[int] = 0  # what the original script fetched before its start date
    sell_requires_long: ClassVar[bool] = False

    def __init__(self, params: BaseParams | None = None, **overrides: object) -> None:
        p = params if params is not None else self.Params()
        if not isinstance(p, self.Params):
            raise TypeError(f"{type(self).__name__} expects {self.Params.__qualname__}, got {type(p).__name__}")
        self.params = dataclasses.replace(p, **overrides) if overrides else p

    @property
    def legacy(self) -> bool:
        return bool(self.params.legacy)

    def validate(self, df: pd.DataFrame) -> None:
        missing = [c for c in self.required_columns if c not in df.columns]
        if missing:
            raise KeyError(f"{self.name} needs columns {', '.join(missing)}")

    @abstractmethod
    def compute(self, df: pd.DataFrame) -> pd.DataFrame:
        """Indicator columns on ``df``'s index."""

    @abstractmethod
    def rules(self, df: pd.DataFrame, ind: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        """(buy condition, sell condition) as boolean Series."""

    def plot_spec(self) -> PlotSpec:
        return PlotSpec()

    def finalize(self, signals: pd.Series) -> pd.Series:
        """Hook to adjust the final signal series (used by one legacy mode)."""
        return signals

    def run(self, df: pd.DataFrame, start: str | pd.Timestamp | None = None) -> StrategyOutput:
        """Compute indicators on all of ``df`` (warm-up included), then run the state machine from ``start``."""
        self.validate(df)
        ind = self.compute(df)
        buy, sell = self.rules(df, ind)
        if start is not None:
            keep = df.index >= pd.Timestamp(start)
            ind, buy, sell = ind[keep], buy[keep], sell[keep]
        signals = self.finalize(state_machine(buy, sell, sell_requires_long=self.sell_requires_long))
        return StrategyOutput(signals=signals, indicators=ind, buy=buy, sell=sell)

    def generate_signals(self, df: pd.DataFrame, start: str | pd.Timestamp | None = None) -> pd.Series:
        """Series of {1, -1, 0}: +1 buy, -1 sell, decided at each bar's close."""
        return self.run(df, start).signals

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.params})"
