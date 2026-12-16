from __future__ import annotations

import matplotlib
import numpy as np
import pandas as pd
import pytest

matplotlib.use("Agg")


def make_ohlcv(n: int = 600, seed: int = 7, start: str = "2018-01-01") -> pd.DataFrame:
    """A reproducible random-walk OHLCV frame (high >= open/close >= low)."""
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, n)))
    open_ = close * np.exp(rng.normal(0, 0.006, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    volume = rng.integers(1_000_000, 5_000_000, n).astype(float)
    idx = pd.bdate_range(start, periods=n, name="datetime")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=idx)


@pytest.fixture
def ohlcv() -> pd.DataFrame:
    return make_ohlcv()


@pytest.fixture
def tiny() -> pd.DataFrame:
    """Six hand-made bars used for hand-computed indicator values."""
    rows = [(10, 11, 9, 10), (10, 12, 10, 11), (11, 13, 10, 12), (12, 12, 9, 10), (10, 11, 8, 9), (13, 15, 13, 14)]
    idx = pd.bdate_range("2024-01-01", periods=len(rows), name="datetime")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float)
