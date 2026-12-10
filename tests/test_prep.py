from datetime import datetime

import numpy as np
import pandas as pd

from algotrade.config import load_config
from algotrade.prep import build_plan, equity_idea, levels, plan_date_for
from algotrade.timeutil import IST


def daily(trend=1.0, n=60, last_range=None, start=500.0):
    t = pd.date_range("2026-09-01", periods=n, freq="B", tz=IST)
    close = start + np.arange(n) * trend + np.where(np.arange(n) % 2, -1.5, 1.5) * abs(trend) * 2
    df = pd.DataFrame({"time": t, "open": close - 0.5 * trend, "high": close + 4, "low": close - 4,
                       "close": close, "volume": 1000})
    if last_range:
        df.loc[n - 1, "high"] = df.loc[n - 1, "close"] + last_range / 2
        df.loc[n - 1, "low"] = df.loc[n - 1, "close"] - last_range / 2
    return df


def test_plan_date():
    assert plan_date_for(datetime(2026, 12, 10, 16, 0, tzinfo=IST)).isoformat() == "2026-12-11"
    assert plan_date_for(datetime(2026, 12, 11, 16, 0, tzinfo=IST)).isoformat() == "2026-12-14"   # Fri -> Mon
    assert plan_date_for(datetime(2026, 12, 14, 8, 0, tzinfo=IST)).isoformat() == "2026-12-14"    # Mon pre-open


def test_levels_and_equity_idea_for_10k():
    lv = levels(daily(trend=0.5, last_range=2))
    assert lv["trend"] == "UP" and lv["nr7"] and lv["inside_day"]
    cfg = load_config()
    idea = equity_idea("ABC", lv, cfg)
    assert idea and idea["qty"] >= 1
    assert idea["capital_used"] <= cfg["capital"]
    assert idea["risk_rupees"] <= cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100 + 1
    assert equity_idea("XYZ", levels(daily(trend=-0.5)), cfg) is None     # downtrend: no long idea


def test_build_plan_tables():
    cfg = load_config()
    uni = pd.DataFrame([dict(underlying="NIFTY", is_index=True, lot_size=65),
                        dict(underlying="ABC", is_index=False, lot_size=500)])
    chain = pd.DataFrame([dict(underlying="NIFTY", pcr=1.1, max_pain=24500, support=24400, resistance=24700)])
    o, e = build_plan({"NIFTY": daily(trend=2, start=24400), "ABC": daily(trend=0.5, last_range=2)},
                      uni, chain, {"NIFTY": 100.0, "ABC": 20.0}, cfg)
    assert set(o["underlying"]) == {"NIFTY", "ABC"}
    n = o[o["underlying"] == "NIFTY"].iloc[0]
    assert n["buy_ce_above"] > n["close"] > n["buy_pe_below"] and n["fits_capital"] == "yes"
    assert o[o["underlying"] == "ABC"].iloc[0]["fits_capital"] == "no"      # 20 x 500 = ₹10k > 80%
    assert list(e["symbol"]) == ["ABC"]                                      # indices never in equity list


def test_plan_storage_roundtrip(tmp_path):
    from algotrade.storage import Store

    s = Store(tmp_path / "t.db")
    s.save_plan("2026-12-11", "2026-12-10T16:00", pd.DataFrame([{"underlying": "NIFTY", "score": 1}]), pd.DataFrame())
    s.save_plan("2026-12-11", "2026-12-10T17:00", pd.DataFrame([{"underlying": "NIFTY", "score": 2}]), pd.DataFrame())
    d, b, o, e = s.latest_plan()
    assert d == "2026-12-11" and b.endswith("17:00") and list(o["score"]) == [2] and e.empty


class FakeGroww:
    def __init__(self, fail=None):
        self.fail = fail

    def get_all_instruments(self):
        rows = []
        for sym, tok in [("NIFTY", "26000"), ("ABC", "111")]:
            rows.append(dict(exchange="NSE", segment="FNO", instrument_type="CE", underlying_symbol=sym, strike_price="100",
                             lot_size="65", expiry_date="2099-12-31", underlying_exchange_token=tok,
                             exchange_token="9" + tok, groww_symbol=f"NSE-{sym}-X", trading_symbol=f"{sym}X"))
            rows.append(dict(exchange="NSE", segment="CASH", instrument_type="EQ", underlying_symbol=None, strike_price=None,
                             lot_size="1", expiry_date=None, underlying_exchange_token=None, exchange_token=tok,
                             groww_symbol=f"NSE-{sym}", trading_symbol=sym))
        return pd.DataFrame(rows)

    def get_historical_candles(self, **kw):
        if self.fail:
            raise Exception(self.fail)
        assert kw["groww_symbol"] in ("NSE-NIFTY", "NSE-ABC")
        d = daily(trend=0.5, last_range=2)
        return {"candles": [[int(t.timestamp()), o, h, l, c, v] for t, o, h, l, c, v in d.itertuples(index=False)]}


CFG = load_config()


def _patch(monkeypatch, tmp_path):
    import algotrade.config as c
    monkeypatch.setattr(c, "ROOT", tmp_path)


def test_prep_run_writes_status_and_plan(monkeypatch, tmp_path):
    import json

    from algotrade.prep import run
    from algotrade.ratelimit import RateLimiter
    from algotrade.storage import Store

    _patch(monkeypatch, tmp_path)
    store = Store(tmp_path / "m.db")
    run(FakeGroww(), store, CFG, RateLimiter(1000, 100000))
    st = json.loads((tmp_path / "data" / "prep_status.json").read_text())
    assert st["state"] == "done" and "ready" in st["message"]
    d, b, o, e = store.latest_plan()
    assert set(o["underlying"]) == {"NIFTY", "ABC"}


def test_prep_run_forbidden_shows_plain_message(monkeypatch, tmp_path):
    import json

    import pytest

    from algotrade.prep import run
    from algotrade.ratelimit import RateLimiter
    from algotrade.storage import Store

    _patch(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError):
        run(FakeGroww(fail="Access Forbidden. Your API token does not have the required roles"),
            Store(tmp_path / "m.db"), CFG, RateLimiter(1000, 100000))
    st = json.loads((tmp_path / "data" / "prep_status.json").read_text())
    assert st["state"] == "failed" and "Free Trial" in st["message"]
