import numpy as np
import pandas as pd

from algotrade.mood import advice, market_mood, tilt, zone
from algotrade.timeutil import IST


def s(drift, n=260, start=100.0):
    c = start * np.exp(np.arange(n) * drift)
    return pd.DataFrame({"time": pd.date_range("2025-12-01", periods=n, freq="B", tz=IST), "open": c, "high": c * 1.01,
                         "low": c * 0.99, "close": c, "volume": 1.0})


def shares(up: bool, n=40):
    return {f"S{i}": {"change_pct": 1 if up else -1, "close": 110 if up else 90, "ema50": 100, "ema_long": 100,
                      "high_52w": 111 if up else 200, "low_52w": 50 if up else 89} for i in range(n)}


def test_greed_vs_fear():
    g = market_mood(s(0.003), s(-0.002, start=20), 1.3, shares(True))
    f = market_mood(s(-0.003), s(0.003, start=10), 0.7, shares(False))
    assert g["value"] > 70 and g["zone"] in ("Greed", "Extreme Greed")
    assert f["value"] < 30 and f["zone"] in ("Fear", "Extreme Fear")
    assert len(g["components"]) == 9


def test_zone_tilt_advice():
    assert zone(10) == "Extreme Fear" and zone(50) == "Neutral" and zone(90) == "Extreme Greed"
    assert tilt(100) == 5 and tilt(0) == -5 and tilt(None) == 0
    assert "fearful" in advice(10) and market_mood(None, None, None, {})["value"] is None
