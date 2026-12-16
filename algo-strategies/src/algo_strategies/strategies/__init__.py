"""The 23 strategies. Importing this package registers them all (see :mod:`.registry`)."""

from . import advanced, momentum, overlap, trend, volatility  # noqa: F401  (registers the strategies)
from .base import BaseParams, Line, Panel, PlotSpec, Strategy, StrategyOutput
from .registry import REGISTRY, create, get, names, parse_params, register

__all__ = [
    "REGISTRY", "BaseParams", "Line", "Panel", "PlotSpec", "Strategy", "StrategyOutput", "create", "get", "names",
    "parse_params", "register",
]
