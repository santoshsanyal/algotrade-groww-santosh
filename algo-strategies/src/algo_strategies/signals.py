"""Signal helpers: crossings, "held for k bars", the original no-repeat state machine, and positions.

A signal series holds +1 (buy), -1 (sell) and 0 (nothing). It is decided at a bar's close; the backtester applies it
from the next bar.
"""

from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

Level = Union[pd.Series, float, int]  # Union, not |: the console still runs Python 3.9


def _prev(x: Level) -> Level:
    return x.shift(1) if isinstance(x, pd.Series) else x


def crosses_above(a: pd.Series, b: Level) -> pd.Series:
    """True on bars where ``a`` moves from below ``b`` to above it: ``a[-1] < b[-1] and a > b`` (strict, as in the
    original scripts). ``b`` may be a Series or a number. Uses ``shift``, so bar 0 is never a cross."""
    return ((_prev(a) < _prev(b)) & (a > b)).fillna(False).astype(bool)


def crosses_below(a: pd.Series, b: Level) -> pd.Series:
    """True on bars where ``a`` moves from above ``b`` to below it: ``a[-1] > b[-1] and a < b``."""
    return ((_prev(a) > _prev(b)) & (a < b)).fillna(False).astype(bool)


def held(x: pd.Series, bars: int, below: float | None = None, above: float | None = None) -> pd.Series:
    """True when each of the previous ``bars`` values (not the current one) was below ``below`` (or above
    ``above``). ``held(cc, 4, below=0) & (cc > 0)`` is the Coppock / Disparity buy rule."""
    if (below is None) == (above is None):
        raise ValueError("pass exactly one of below= or above=")
    ok = pd.Series(True, index=x.index)
    for k in range(1, bars + 1):
        prev = x.shift(k)
        ok &= (prev < below) if below is not None else (prev > above)
    return ok.fillna(False).astype(bool)


def state_machine(buy: pd.Series, sell: pd.Series, sell_requires_long: bool = False) -> pd.Series:
    """The original scripts' signal loop, vectorized.

    The state starts at 0. A bar whose buy condition holds emits +1 unless the state is already +1; otherwise a bar
    whose sell condition holds emits -1 unless the state is already -1 (the buy condition is checked first, as in the
    originals' ``if buy ... elif sell``). So a signal fires only on the first bar of a new state and never repeats.
    ``sell_requires_long=True`` ignores sells until the first buy (Stochastics + MACD). NaN conditions count as False.
    """
    # "boolean" (nullable) first: fillna on an object Series warns in pandas 2.2
    b = buy.astype("boolean").fillna(False).to_numpy(dtype=bool)
    s = sell.astype("boolean").fillna(False).to_numpy(dtype=bool)
    raw = np.where(b, 1, np.where(s, -1, 0)).astype(np.int8)
    if sell_requires_long:
        first_buy = int(np.argmax(raw == 1)) if (raw == 1).any() else len(raw)
        raw[:first_buy] = 0
    state = pd.Series(raw, dtype=float).replace(0, np.nan).ffill().fillna(0).to_numpy()
    prev = np.concatenate([[0.0], state[:-1]])
    out = np.where((raw != 0) & (raw != prev), raw, 0).astype(np.int8)
    return pd.Series(out, index=buy.index, name="signal")


def to_positions(signals: pd.Series, allow_short: bool = False, start: float = 0.0) -> pd.Series:
    """Positions decided at each bar's close: +1 after a buy; after a sell 0 (long-only) or -1 (``allow_short``);
    otherwise the previous position. Starts at ``start`` (flat by default: the originals started fully invested)."""
    sell_to = -1.0 if allow_short else 0.0
    pos = signals.astype(float).map({1.0: 1.0, -1.0: sell_to, 0.0: np.nan})
    return pos.ffill().fillna(start).rename("position")
