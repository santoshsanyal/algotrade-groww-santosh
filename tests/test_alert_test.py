"""The live breakout alerts tested on past data (algotrade/backtest_alerts.py)."""
import json
import sys
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from mockgroww import Forbidden, MockGroww  # noqa: E402
from test_e2e import home  # noqa: E402,F401  (fixture)

import algotrade.config as config  # noqa: E402
from algotrade import backtest_alerts as bt  # noqa: E402
from algotrade.ratelimit import RateLimiter  # noqa: E402
from algotrade.storage import Store  # noqa: E402
from algotrade.timeutil import IST  # noqa: E402

FAST = RateLimiter(10**6, 10**7)
EXIT = dtime(15, 10)


def candles(day, closes, start="09:15", spread=4.0):
    t0 = pd.Timestamp(f"{day} {start}", tz=IST)
    rows, prev = [], closes[0]
    for i, c in enumerate(closes):
        rows.append(dict(time=t0 + timedelta(minutes=5 * i), open=prev, high=max(prev, c) + spread / 2,
                         low=min(prev, c) - spread / 2, close=c, volume=1.0))
        prev = c
    return pd.DataFrame(rows)


def test_helpers():
    assert bt.parse_contract("NSE-NIFTY-30Sep25-24650-CE") == (date(2025, 9, 30), 24650.0, "CE")
    assert bt.parse_contract("NSE-BAJAJ-AUTO-07Oct25-9000.5-PE") == (date(2025, 10, 7), 9000.5, "PE")
    assert bt.parse_contract("NSE-NIFTY-30Sep25-FUT") is None and bt.parse_contract("junk") is None
    ex = [date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 15)]
    assert bt.expiry_for(date(2026, 12, 2), ex) == date(2026, 12, 8)
    assert bt.expiry_for(date(2026, 12, 8), ex) == date(2026, 12, 15)          # expiry day -> next, like live
    assert bt.expiry_for(date(2026, 12, 16), ex) is None
    c = [("A", 24500.0, "CE"), ("B", 24550.0, "CE"), ("C", 24500.0, "PE")]
    assert bt.pick_atm(c, "CE", 24530) == ("B", 24550.0) and bt.pick_atm(c, "PE", 24530) == ("C", 24500.0)
    assert bt.pick_atm(c, "CE", 30000) is None                                 # nothing near the price
    cost = bt.round_trip_costs(100, 110, 65)
    assert 55 < cost < 65                                                      # ₹40 brokerage + taxes on ~₹14k


def test_simulate_outcomes():
    t = pd.Timestamp("2026-12-10 10:00", tz=IST)
    opt = lambda rows: pd.DataFrame([dict(time=t + timedelta(minutes=5 * i), open=o, high=h, low=lo, close=c)  # noqa: E731
                                     for i, (o, h, lo, c) in enumerate(rows)])
    base = (100, 101, 99, 100)
    assert bt.simulate(opt([base, (100, 121, 99, 118)]), t, 100, 90, 120, EXIT)[::2] == (120.0, "target")
    assert bt.simulate(opt([base, (100, 101, 89, 95)]), t, 100, 90, 120, EXIT)[::2] == (90.0, "stop-loss")
    assert bt.simulate(opt([base, (100, 125, 85, 110)]), t, 100, 90, 120, EXIT)[2] == "stop-loss"   # both: stop
    assert bt.simulate(opt([base, (80, 82, 78, 80)]), t, 100, 90, 120, EXIT)[::2] == (80.0, "stop-loss (gap)")
    late = pd.DataFrame([dict(time=pd.Timestamp("2026-12-10 15:05", tz=IST), open=105, high=106, low=104, close=105),
                         dict(time=pd.Timestamp("2026-12-10 15:10", tz=IST), open=130, high=130, low=130, close=130)])
    assert bt.simulate(late, t, 100, 90, 120, EXIT)[::2] == (105.0, "3:10 PM exit")   # nothing after 3:10 PM


def test_stops_are_priced_like_live_fills():
    """A stop hit inside a candle sells 1.5% below the stop (never below that candle's low); a gap sells at the
    open and a target at the target. Slippage is at least one tick."""
    cfg = {"capital": 100000, "risk": {"risk_per_trade_pct": 1.0}, "alert_test": {}}
    row = {"priced_with": "option prices", "entry": 100.0, "stop_loss": 94.0, "lot_size": 65, "r_gross": -1.0}
    rows = pd.DataFrame([{**row, "exit": 94.0, "result": "stop-loss", "exit_low": 90.0},
                         {**row, "exit": 94.0, "result": "stop-loss", "exit_low": 93.5},
                         {**row, "exit": 94.0, "result": "stop-loss", "exit_low": None},     # older tests: no low
                         {**row, "exit": 90.0, "result": "stop-loss (gap)", "exit_low": None},
                         {**row, "exit": 112.0, "result": "target", "exit_low": None}])
    out = bt.with_rupees(rows, cfg)
    assert list(out["exit"]) == [92.55, 93.5, 92.55, 90.0, 112.0]
    assert list(out["exit_hit"]) == [94.0, 94.0, 94.0, 90.0, 112.0]
    off = bt.with_rupees(rows, {**cfg, "alert_test": {"stop_slip_pct": 0}})
    assert list(off["exit"]) == [94.0, 94.0, 94.0, 90.0, 112.0]
    assert (out["pnl"] <= off["pnl"]).all() and (out["pnl"] < off["pnl"]).sum() == 3
    cheap = pd.DataFrame([{**row, "entry": 2.0, "stop_loss": 1.5, "exit": 4.0, "result": "target"}])
    assert bt.with_rupees(cheap, cfg)["pnl"].iloc[0] < bt.with_rupees(cheap, {**cfg, "alert_test": {"slippage_min_ticks": 0}})["pnl"].iloc[0]


def test_replay_never_looks_ahead():
    """An alert must come out the same whether or not the rest of the day exists (no peeking at later candles)."""
    g = MockGroww(intraday=True)
    days = sorted({t.date() for t in g.series["NIFTY"]["time"]})[-15:]
    found = 0
    for prev, d in zip(days, days[1:]):
        day = pd.DataFrame(g._day_path("NIFTY", d), columns=["time", "open", "high", "low", "close", "volume"])
        pv = pd.DataFrame(g._day_path("NIFTY", prev), columns=["time", "open", "high", "low", "close", "volume"])
        full = bt.replay_day("NIFTY", day, pv["high"].max(), pv["low"].min())
        for b in full:
            found += 1
            cut = day[day["time"] <= pd.Timestamp(b.time)]
            again = bt.replay_day("NIFTY", cut, pv["high"].max(), pv["low"].min())
            assert any(a.time == b.time and a.kind == b.kind and a.direction == b.direction for a in again)
            bar_close = (pd.Timestamp(b.time) + timedelta(minutes=5)).time()
            assert dtime(9, 30) <= bar_close <= dtime(14, 45)
    assert found > 0


class OneDay:
    """A fake Groww with one breakout day: NIFTY breaks its opening range up at 09:50 and keeps going."""

    def __init__(self, option_path):
        self.option_path = option_path

    def __call__(self, name, **kw):
        if name == "get_expiries":
            return {"expiries": ["2026-12-15"]}
        if name == "get_contracts":
            return {"contracts": [f"NSE-NIFTY-15Dec26-{k}-{s}" for k in range(24300, 24800, 50) for s in ("CE", "PE")]}
        raise AssertionError(name)


def test_alert_priced_with_option_candles():
    day = candles("2026-12-10", [24500, 24505, 24495, 24500, 24502, 24498, 24501, 24540, 24560, 24580, 24600, 24620])
    prev = candles("2026-12-09", [24400, 24450, 24480])
    opt_rows = []

    def option_day(g, d):
        assert g == "NSE-NIFTY-15Dec26-24550-CE"          # at the money when the alert fired (24540)
        t = day["time"]
        prem = [100, 101, 99, 100, 101, 99, 100, 112, 125, 140, 160, 170]
        opt_rows.extend(prem)
        return pd.DataFrame(dict(time=t, open=prem, high=[p + 1 for p in prem], low=[p - 1 for p in prem], close=prem))

    alerts = bt.replay_day("NIFTY", day, float(prev["high"].max()), float(prev["low"].min()))
    orb = [b for b in alerts if b.kind == "ORB"]
    assert orb and orb[0].direction == "UP"
    st = {"rr": 2.0}
    row = bt._price_alert(orb[0], "NIFTY", date(2026, 12, 10), day, 65, EXIT, st,
                          lambda d: [date(2026, 12, 15)],
                          lambda e: [(g, *bt.parse_contract(g)[1:]) for g in OneDay(None)("get_contracts")["contracts"]],
                          option_day)
    assert row["priced_with"] == "option prices" and row["entry"] == 112
    assert row["stop_loss"] < 112 < row["target"] and row["result"] == "target" and row["r_gross"] == pytest.approx(2.0)
    cfg = config.load_config()
    t = bt.with_rupees(pd.DataFrame([row]), cfg)
    assert t["lots"].iloc[0] >= 1 and 0 < t["r_net"].iloc[0] < 2.0 and t["pnl"].iloc[0] > 0      # costs come off


def test_full_run_on_fake_groww(home):  # noqa: F811
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    out = bt.run(MockGroww(intraday=True), store, cfg, FAST, days=10, stocks=2)
    st = json.loads((home / "data" / bt.STATUS_FILE).read_text())
    assert st["state"] == "done" and "past alerts" in st["message"]
    tr = store.plan_table("alert_test_trades")
    meta = json.loads(store.plan_table("alert_test_meta")["json"].iloc[0])
    assert meta["days"] == 10 and set(meta["symbols"]) >= {"NIFTY", "BANKNIFTY"} and len(meta["symbols"]) == 4
    assert not tr.empty and (tr["priced_with"] == "option prices").all()
    assert set(tr["level"]) <= {"ORB", "PDH", "PDL", "RANGE", "MOVE"} and set(tr["result"]) <= {
        "target", "stop-loss", "stop-loss (gap)", "3:10 PM exit", "no later prices"}
    stops = tr[tr["result"] == "stop-loss"]           # the low of the candle that hit the stop, for the fill
    assert len(stops) and (stops["exit_low"] <= stops["stop_loss"]).all()
    s = out["summary"]
    assert s["alerts"] == len(tr) and s["basis"] == "option prices" and s["pnl"] is not None
    assert sum(g["alerts"] for g in s["by_level"]) == s["alerts"] and len(s["equity"]) == s["priced"]
    # rupees follow the current settings without re-running
    config.save_settings(500000, 2.0, 5.0)
    s2 = bt.summarise(tr, config.load_config())
    assert s2["risk_per_trade"] == 10000 and abs(s2["pnl"]) > abs(s["pnl"])


def test_without_option_history_results_are_estimates(home):  # noqa: F811
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    out = bt.run(MockGroww(intraday=True, no_option_history={"NIFTY"}), store, cfg, FAST, days=8, symbols=["NIFTY"])
    s = out["summary"]
    assert s["alerts"] > 0 and s["basis"] == "estimate" and s["pnl"] is None and s["priced"] == 0
    assert (store.plan_table("alert_test_trades")["priced_with"] == "estimate").all()


def test_forbidden_explains_the_plan(home):  # noqa: F811
    class NoHistory(MockGroww):
        def get_historical_candles(self, **kw):
            raise Forbidden("Access Forbidden. required roles")
    cfg = config.load_config()
    with pytest.raises(RuntimeError, match="Free Trial"):
        bt.run(NoHistory(intraday=True), Store(home / "x.db"), cfg, FAST, days=5, symbols=["NIFTY"])
    assert json.loads((home / "data" / bt.STATUS_FILE).read_text())["state"] == "failed"


def test_waits_for_the_plan_build(home, monkeypatch):  # noqa: F811
    from algotrade import prep
    busy = iter([4242, 4242, None])
    monkeypatch.setattr(prep, "_other_build_running", lambda: next(busy, None))
    naps = []
    monkeypatch.setattr(bt._time, "sleep", naps.append)
    bt.run(MockGroww(intraday=True), Store(home / "x.db"), config.load_config(), FAST, days=5, symbols=["NIFTY"])
    assert naps == [10, 10]


def test_dashboard_endpoints(home, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from webapp import server
    monkeypatch.setenv("ALGOTRADE_HOME", str(home))
    monkeypatch.setenv("ALGOTRADE_NO_AUTOSTART", "1")
    server._stores.clear()
    with TestClient(server.app) as c:
        a = c.get("/api/alert-test").json()
        assert a["status"]["state"] == "never" and a["meta"] is None and a["summary"]["alerts"] == 0
        cfg = config.load_config()
        bt.run(MockGroww(intraday=True), Store(home / cfg["storage"]["sqlite_path"]), cfg, FAST, days=6, stocks=0)
        a = c.get("/api/alert-test").json()
        assert a["meta"]["days"] == 6 and a["summary"]["alerts"] == len(a["trades"]) > 0
        assert a["trades"][0]["time"] >= a["trades"][-1]["time"] and "pnl" in a["trades"][0]

        class P:
            pid = 999999
        calls = []
        monkeypatch.setattr(server.subprocess, "Popen", lambda args, **k: calls.append(args) or P())
        r = c.post("/api/alert-test/run", json={"days": 40, "stocks": 10}).json()
        assert r["started"] and calls[0][-4:] == ["--days", "40", "--stocks", "10"]
        assert c.post("/api/alert-test/run", json={"days": 2}).status_code == 422
    server._stores.clear()
