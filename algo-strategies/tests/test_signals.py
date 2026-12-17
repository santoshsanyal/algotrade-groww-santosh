"""Crossing helpers, the no-repeat state machine and positions."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algo_strategies.signals import crosses_above, crosses_below, held, state_machine, to_positions


def s(values, dtype=float) -> pd.Series:
    return pd.Series(values, dtype=dtype)


def test_crosses_against_a_level():
    x = s([1, 2, 3, 2, 1])
    assert crosses_above(x, 2.5).tolist() == [False, False, True, False, False]
    assert crosses_below(x, 2.5).tolist() == [False, False, False, True, False]


def test_crosses_are_strict_and_bar_zero_never_crosses():
    x = s([1, 2.5, 3])  # touching the level is not a cross, as in the originals
    assert not crosses_above(x, 2.5).any()
    assert not crosses_above(s([3, 1, 5]), 2).iloc[0]


def test_crosses_against_a_series_and_nan():
    a, b = s([1, 3, np.nan, 3, 1]), s([2, 2, 2, 2, 2])
    assert crosses_above(a, b).tolist() == [False, True, False, False, False]
    assert crosses_below(a, b).tolist() == [False, False, False, False, True]


def test_held():
    x = s([-1, -2, -3, -4, 5, 6])
    assert held(x, 4, below=0).tolist() == [False, False, False, False, True, False]
    with pytest.raises(ValueError):
        held(x, 2)


def test_state_machine_never_repeats_a_direction():
    buy = s([True, True, False, False, True, True], bool)
    sell = s([False, False, True, True, False, False], bool)
    assert state_machine(buy, sell).tolist() == [1, 0, -1, 0, 1, 0]


def test_state_machine_allows_a_first_sell_unless_told_not_to():
    buy, sell = s([False, True], bool), s([True, False], bool)
    assert state_machine(buy, sell).tolist() == [-1, 1]
    assert state_machine(buy, sell, sell_requires_long=True).tolist() == [0, 1]


def test_state_machine_buy_condition_is_checked_first():
    both = s([True, True, False], bool)
    assert state_machine(both, both).tolist() == [1, 0, 0]


def test_state_machine_treats_nan_as_false():
    buy = pd.Series([np.nan, True, np.nan], dtype=object)
    sell = pd.Series([np.nan, np.nan, True], dtype=object)
    assert state_machine(buy, sell).tolist() == [0, 1, -1]


def test_positions_start_flat_long_only_and_short():
    sig = s([0, 1, 0, 0, -1, 0], int)
    assert to_positions(sig).tolist() == [0, 1, 1, 1, 0, 0]
    assert to_positions(sig, allow_short=True).tolist() == [0, 1, 1, 1, -1, -1]
    assert to_positions(s([-1, 0, 1], int)).tolist() == [0, 0, 1]
