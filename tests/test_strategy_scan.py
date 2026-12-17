"""The 23 classic strategies (algo-strategies/) run on the plan's stored daily candles."""
import numpy as np
import pandas as pd
import pytest

from algotrade import strategy_scan as ss
from algotrade.timeutil import IST


def daily(n=220, drift=0.001, vol=0.015, seed=1, start=500.0, est=0.0):
    """Store.load_daily()-shaped candles: tz-aware time, OHLCV and open_est."""
    rng = np.random.default_rng(seed)
    c = start * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.003, n))
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.01, n))
    lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.01, n))
    return pd.DataFrame(dict(time=pd.date_range("2026-02-02", periods=n, freq="B", tz=IST), open=o, high=h, low=lo,
                             close=c, volume=rng.integers(200_000, 400_000, n).astype(float),
                             open_est=rng.uniform(size=n) < est))


def test_to_frame_gives_a_naive_daily_index():
    d = daily(30)
    d = pd.concat([d, d.tail(1)])                                       # a repeated day is kept once
    f = ss.to_frame(d)
    assert f.index.tz is None and f.index.is_monotonic_increasing and not f.index.has_duplicates
    assert len(f) == 30 and list(f.columns) == ["open", "high", "low", "close", "volume", "open_est"]
    assert f.index[0] == pd.Timestamp("2026-02-02")


def test_scan_symbol_one_row_per_strategy():
    st, _ = ss.package()
    rows = ss.scan_symbol("ABC", daily(), {})
    assert [r["strategy"] for r in rows] == st.names() and len(rows) == 23
    assert [r["number"] for r in rows] == list(range(1, 24))
    for r in rows:
        assert r["signal"] in (-1, 0, 1) and r["position"] in (0, 1)
        assert r["bars"] == 220 - ss.DEFAULTS["warmup_bars"] and r["from_date"] == "2026-04-27"
        assert r["date"] == "2026-12-04" and r["close"] > 0
        assert r["exposure"] is not None and 0 <= r["exposure"] <= 1 and r["bh_return"] is not None
        if r["last_signal"]:
            assert r["last_signal_date"] <= r["date"] and r["bars_since"] >= 0 and r["last_signal_close"] > 0
            assert r["position"] == (r["last_signal"] == 1)
        if r["open_trade_return"] is not None:
            assert r["position"] == 1                                     # an open trade means it is long now
    assert sum(r["trades"] for r in rows) > 0


def test_scan_symbol_skips_rvi_on_estimated_opens_and_short_history():
    names = {r["strategy"] for r in ss.scan_symbol("EST", daily(est=0.5), {})}
    assert "rvi" not in names and len(names) == 22                    # RVI needs real opening prices
    assert "rvi" in {r["strategy"] for r in ss.scan_symbol("OK", daily(est=0.1), {})}
    assert ss.scan_symbol("NEW", daily(90), {}) == []                   # under min_bars
    assert ss.scan_symbol("NEW", daily(90), {"strategies": {"min_bars": 80, "warmup_bars": 40}})


def test_costs_lower_the_returns():
    cheap = ss.scan_symbol("ABC", daily(), {"strategies": {"commission_bps": 0, "slippage_bps": 0}})
    dear = ss.scan_symbol("ABC", daily(), {"strategies": {"commission_bps": 50, "slippage_bps": 20}})
    for a, b in zip(cheap, dear):
        assert a["trades"] == b["trades"] and a["signal"] == b["signal"]
        if a["trades"]:
            assert b["total_return"] < a["total_return"]


def test_scan_and_summary():
    data = {"UP": daily(seed=2, drift=0.003), "DOWN": daily(seed=3, drift=-0.003), "NEW": daily(50),
            "EMPTY": pd.DataFrame()}
    out = ss.scan(data, {})
    sig, summ, meta = (out[t] for t in ss.TABLES)
    assert set(sig["symbol"]) == {"UP", "DOWN"} and len(sig) == 46
    assert len(summ) == 23 and list(summ["number"]) == list(range(1, 24)) and (summ["symbols"] == 2).all()
    m = meta.iloc[0]
    assert m["symbols"] == 2 and m["short_history"] == 1 and m["failed"] == 0 and m["universe"] == "fno"
    assert m["commission_bps"] == 15 and m["to_date"] == "2026-12-04"
    row = summ.set_index("strategy").loc["macd"]
    g = sig[sig["strategy"] == "macd"]
    assert row["trades"] == g["trades"].sum() and row["long_now"] == g["position"].sum()
    assert row["median_return"] == pytest.approx(g["total_return"].median())
    assert row["beat_bh"] == pytest.approx((g["total_return"] > g["bh_return"]).mean())
    assert (summ["buys_today"] + summ["sells_today"] <= 2).all()


def test_one_bad_symbol_does_not_stop_the_scan(monkeypatch):
    real = ss.scan_symbol

    def flaky(sym, df, cfg=None):
        if sym == "BAD":
            raise ValueError("broken candles")
        return real(sym, df, cfg)

    monkeypatch.setattr(ss, "scan_symbol", flaky)
    out = ss.scan({"BAD": daily(), "OK": daily(seed=4)}, {})
    assert set(out["plan_strategy_signals"]["symbol"]) == {"OK"}
    assert out["plan_strategy_meta"].iloc[0]["failed"] == 1


def test_empty_scan():
    out = ss.scan({}, {})
    assert out["plan_strategy_signals"].empty and out["plan_strategy_summary"].empty
    assert out["plan_strategy_meta"].iloc[0]["symbols"] == 0


def test_pick_symbols():
    analysed, fno = {"ABC", "XYZ", "NIFTY", "PENNY"}, {"NIFTY", "ABC", "NOTRATED"}
    assert ss.pick_symbols(analysed, fno, {}) == ["ABC", "NIFTY"]
    assert ss.pick_symbols(analysed, fno, {"strategies": {"universe": "all"}}) == ["ABC", "NIFTY", "PENNY", "XYZ"]


def test_prep_hook_never_stops_the_plan(monkeypatch):
    from algotrade import prep

    monkeypatch.setattr(prep, "_status", lambda *a, **k: None)
    off = prep.run_strategies({"ABC": daily()}, {"ABC"}, {"ABC"}, {"strategies": {"enabled": False}})
    assert set(off) == set(ss.TABLES) and all(t.empty for t in off.values())
    monkeypatch.setattr(ss, "scan", lambda *a, **k: 1 / 0)
    broken = prep.run_strategies({"ABC": daily()}, {"ABC"}, {"ABC"}, {})
    assert all(t.empty for t in broken.values())
