"""The web dashboard's API, on demo data built from the fake Groww."""
import json
import os
import re
import sys
from datetime import time as dtime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_e2e import home  # noqa: E402,F401  (fixture)

from fastapi.testclient import TestClient  # noqa: E402


def _clock(monkeypatch, at):
    """Pin the dashboard's clock (the demo pretends to be inside its latest session)."""
    import algotrade.timeutil as tu
    from webapp import server
    monkeypatch.setattr(server, "now_ist", lambda: at)
    monkeypatch.setattr(tu, "now_ist", lambda: at)


@pytest.fixture
def client(home, monkeypatch):  # noqa: F811
    """Dashboard on a demo plan with everything switched on (ETFs, SME, BSE indices, MCX)."""
    import demo_home

    monkeypatch.setenv("ALGOTRADE_HOME", str(home))
    monkeypatch.setenv("ALGOTRADE_NO_AUTOSTART", "1")
    text = (home / "config.yaml").read_text()
    at = demo_home.build(home, fast=True, extras=True)
    (home / "config.yaml").write_text(text)
    from webapp import server
    _clock(monkeypatch, at)
    server._stores.clear()
    with TestClient(server.app) as c:
        c.demo_at = at
        yield c
    server._stores.clear()


def test_pages_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "AlgoTrade" in r.text and "app.js" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/lightweight-charts.standalone.production.js").status_code == 200


def test_page_and_scripts_fit_together(client):
    """Every tab button leads to a page, every script gets a version (so an update isn't hidden by the browser's
    cache), and everything that sits behind "More" on a phone is in that menu."""
    html = client.get("/").text
    for f in ("app.js", "today.js", "style.css"):
        assert re.search(rf"/static/{re.escape(f)}\?v=\d+", html), f
        assert client.get(f"/static/{f}").status_code == 200
    assert html.index("today.js?v=") < html.index("app.js?v=")               # app.js uses what today.js defines
    pages = set(re.findall(r'<section id="view-(\w+)"', html))
    buttons = set(re.findall(r'data-tab="(\w+)"', html))
    assert buttons <= pages and "today" in buttons
    js, today = client.get("/static/app.js").text, client.get("/static/today.js").text
    assert set(re.findall(r'"(\w+)"', re.search(r"const VIEWS = \[(.*?)\]", js).group(1))) == pages
    more = set(re.findall(r'"(\w+)"', re.search(r"const MORE_TABS = \[(.*?)\]", js).group(1)))
    assert more == set(re.findall(r'data-tab="(\w+)"', html.split('id="dlg-more"')[1].split("</dialog>")[0]))
    top = lambda t: set(re.findall(r"^(?:async )?(?:function|const|let) (\w+)", t, re.M))
    assert not top(js) & top(today)                                         # two scripts, one shared namespace


def test_session_times_for_the_today_page(client, monkeypatch):
    """What "What to do now" is based on: is it a trading day, when does the next session start, and the day's times."""
    from datetime import timedelta

    from algotrade.timeutil import next_trading_day

    d = client.demo_at
    ss = client.get("/api/status").json()["session"]
    assert ss == {"trading_day": True, "next": d.date().isoformat(), "open": "09:15", "alerts_from": "09:30",
                  "alerts_until": "14:45", "exit_by": "15:10", "close": "15:30"}
    _clock(monkeypatch, d.replace(hour=16, minute=0))                       # after the close it is the next trading day
    assert client.get("/api/status").json()["session"]["next"] == next_trading_day(d.date()).isoformat()
    sat = d + timedelta(days=(5 - d.weekday()) % 7)
    _clock(monkeypatch, sat.replace(hour=11))
    ss = client.get("/api/status").json()["session"]
    assert ss["trading_day"] is False and ss["next"] == next_trading_day(sat.date()).isoformat()


def test_status(client):
    s = client.get("/api/status").json()
    assert s["plan"]["plan_date"] and s["collector"]["running"] is False
    assert s["alerts"]["today"] == 2 and s["alerts"]["last"]["underlying"] == "NIFTY"
    assert s["settings"]["risk_per_trade"] == round(s["settings"]["capital"] * s["settings"]["risk_per_trade_pct"] / 100)


def test_plan_has_everything_and_no_affordability_labels(client):
    p = client.get("/api/plan").json()
    syms = {r["underlying"] for r in p["fno"]}
    assert {"NIFTY", "BANKNIFTY", "SENSEX", "MRF"} <= syms
    nifty = next(r for r in p["fno"] if r["underlying"] == "NIFTY")
    assert nifty["is_index"] and len(nifty["spark"]) >= 20 and nifty["pcr"] and nifty["call_oi_wall"]
    assert {r["type"] for r in p["shares"]} == {"Stock", "ETF"}
    assert all(r["qty"] >= 1 for r in p["shares"])                         # never "doesn't fit"
    mrf = next(r for r in p["shares"] if r["symbol"] == "MRF")
    assert mrf["qty"] >= 1 and mrf["capital_used"] > 100000                 # costly share still sized, no cap
    text = json.dumps(p)
    assert "fits_capital" not in text and "more than your capital" not in text
    assert len(p["commodities"]) == 3 and p["track"] and p["mood"]["value"] is not None
    assert p["universe"]["exchange"] == "NSE" and p["universe"]["include_sme"] is True
    assert {k["symbol"] for k in p["skips"]} == {"BRANDNEW", "SUSPENDED"}
    sme = next(r for r in p["shares"] if r["symbol"] == "SMEONE")
    assert sme["sme"] and sme["qty"] % 1200 == 0


def test_switching_off_hides_at_once_and_on_asks_for_a_rebuild(client):
    body = {"capital": 100000, "risk_per_trade_pct": 1, "daily_max_loss_pct": 3}
    r = client.post("/api/settings", json={**body, "include_etfs": False, "include_sme": False,
                                           "include_bse_indices": False, "commodities": False}).json()
    assert r["universe_changed"] and not r["needs_rebuild"]
    p = client.get("/api/plan").json()
    assert "SENSEX" not in {x["underlying"] for x in p["fno"]} and p["commodities"] == []
    assert {x["type"] for x in p["shares"]} == {"Stock"} and not any(x["sme"] for x in p["shares"])
    assert p["hidden"] == {"fno": 1, "stocks": 1}                         # SENSEX and SMEONE, for the counts shown
    r = client.post("/api/settings", json={**body, "include_etfs": True}).json()
    assert r["needs_rebuild"] and r["settings"]["include_etfs"] is True
    assert "ETF" in {x["type"] for x in client.get("/api/plan").json()["shares"]}
    # omitted switches keep their value
    assert client.post("/api/settings", json=body).json()["settings"]["include_sme"] is False


def test_symbol_drilldown(client):
    d = client.get("/api/symbol/NIFTY").json()
    assert len(d["daily"]) >= 200 and d["daily"][-1]["ema20"] and d["fno"]["underlying"] == "NIFTY"
    assert d["chain"] and d["chain_summary"] and d["intraday"] and d["signals"] and d["analysis"]["score"] is not None
    s = client.get("/api/symbol/reliance").json()          # case-insensitive
    assert s["share"]["symbol"] == "RELIANCE" and s["fno"]
    c = client.get("/api/symbol/CRUDEOIL").json()
    assert c["commodity"] and len(c["daily"]) > 50
    nope = client.get("/api/symbol/NOPE")
    assert nope.status_code == 404 and "No data for NOPE" in nope.json()["detail"]
    b = client.get("/api/symbol/BRANDNEW").json()      # listed recently: has a chart, says why it isn't rated
    assert b["skip"]["stage"] == "history" and "price history" in b["skip"]["reason"] and b["daily"]


def test_strategies(client):
    d = client.get("/api/strategies").json()
    assert d["enabled"] and d["universe"] == "fno" and d["plan_date"]
    assert d["meta"]["symbols"] > 5 and d["meta"]["commission_bps"] == 15
    assert len(d["summary"]) == 23 and [r["number"] for r in d["summary"]] == list(range(1, 24))
    assert all(r["signal"] != 0 for r in d["fresh"])
    assert [r["signal"] for r in d["fresh"]] == sorted((r["signal"] for r in d["fresh"]), reverse=True)
    for r in d["fresh"]:
        assert 0 <= r["long_count"] <= r["tested"] <= 23
    s = client.get("/api/symbol/NIFTY").json()
    assert [r["number"] for r in s["strategies"]] == list(range(1, 24)) and s["strategies_meta"]["symbols"]
    assert {"signal", "position", "total_return", "bh_return", "win_rate"} <= set(s["strategies"][0])


def test_live(client):
    L = client.get("/api/live").json()
    assert L["is_today"] and len(L["signals"]) == 2 and {s["action"] for s in L["signals"]} == {"BUY CE", "BUY PE"}
    assert len(L["scanner"]) >= 7 and all(p["change_pct"] is not None for p in L["prices"])


def test_live_prices_come_from_the_collector_file(client, home):
    L = client.get("/api/live").json()
    assert L["prices_basis"] == "prev_close" and L["prices_updated"]
    nifty = next(p for p in L["prices"] if p["symbol"] == "NIFTY")
    assert nifty["change_pct"] == round((nifty["ltp"] / nifty["prev_close"] - 1) * 100, 2) and nifty["is_index"]
    f = home / "data" / "live_prices.json"
    d = json.loads(f.read_text())
    f.write_text(json.dumps({**d, "session": "2000-01-03"}))      # another day's file: not used
    L = client.get("/api/live").json()
    assert L["prices_basis"] == "open" and L["prices"] and all("ltp" in p for p in L["prices"])
    f.write_text("{not json")                                      # half-written / broken: not used either
    assert client.get("/api/live").json()["prices_basis"] == "open"


def test_live_shows_the_last_session_when_the_market_is_closed(client, monkeypatch):
    from algotrade.timeutil import next_trading_day
    at = client.demo_at
    d = next_trading_day(at.date())
    _clock(monkeypatch, at.replace(year=d.year, month=d.month, day=d.day, hour=8, minute=0))   # next morning
    L = client.get("/api/live").json()
    assert not L["market_open"] and L["is_today"] is False and L["session"] == at.date().isoformat()
    assert len(L["signals"]) == 2 and L["prices"]
    assert client.get("/api/status").json()["alerts"]["today"] == 0        # no new-alert sound for old alerts
    n = client.get("/api/symbol/NIFTY").json()
    assert n["intraday"] and n["intraday_is_today"] is False


def test_settings_resize_plan_and_restart(client, monkeypatch):
    from algotrade import backend
    _clock(monkeypatch, client.demo_at.replace(hour=16, minute=0))      # after the close: changes apply at once
    calls = []
    monkeypatch.setattr(backend, "running_pid", lambda: 4242)
    monkeypatch.setattr(backend, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(backend, "start", lambda: calls.append("start"))
    before = {r["symbol"]: r["qty"] for r in client.get("/api/plan").json()["shares"]}
    r = client.post("/api/settings", json={"capital": 500000, "risk_per_trade_pct": 1, "daily_max_loss_pct": 3}).json()
    assert r["saved"] and r["restarted"] and calls == ["stop", "start"] and r["settings"]["risk_per_trade"] == 5000
    after = {x["symbol"]: x for x in client.get("/api/plan").json()["shares"]}
    assert sum(x["qty"] for x in after.values()) > 3 * sum(before.values())
    over = [x["symbol"] for x in after.values()
            if not (x["risk_rupees"] <= 5000 + x["risk_per_share"] * x.get("lot", 1) or x["qty"] == x.get("lot", 1))]
    assert not over, over       # only a single share (or one SME lot) may risk more than the budget
    assert client.post("/api/settings", json={"capital": -1, "risk_per_trade_pct": 1, "daily_max_loss_pct": 3}).status_code == 422


def test_mid_day_rule_changes_wait_for_the_close(client, monkeypatch):
    """While the market is open, changes that add risk or trades wait for the close (the day keeps the rules it
    started with); lowering risk applies at once; the waiting changes show on the Paper tab and can be cancelled."""
    from algotrade import backend
    calls = []
    monkeypatch.setattr(backend, "running_pid", lambda: 4242)
    monkeypatch.setattr(backend, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(backend, "start", lambda: calls.append("start"))
    noon = client.demo_at.replace(hour=12, minute=32)
    _clock(monkeypatch, noon)
    r = client.post("/api/settings", json={"capital": 100000, "risk_per_trade_pct": 50, "daily_max_loss_pct": 99}).json()
    assert r["settings"]["risk_per_trade_pct"] == 1 and not r["restarted"] and calls == []       # today keeps its risk
    assert {c["key"] for c in r["held"]} == {"risk_per_trade_pct", "daily_max_loss_pct"}
    r = client.post("/api/paper/settings", json={"paper_use_track_record": False, "paper_max_lots": 5}).json()
    assert r["settings"]["use_track_record"] is True and r["settings"]["max_lots"] == 5 and r["restarted"]
    assert [c["key"] for c in r["held"]] == ["paper_use_track_record"] and [c["key"] for c in r["applied"]] == ["paper_max_lots"]
    p = client.get("/api/paper").json()
    assert {c["key"] for c in p["pending"]["changes"]} == {"risk_per_trade_pct", "daily_max_loss_pct", "paper_use_track_record"}
    assert client.get("/api/status").json()["pending"]                    # still waiting while the market is open
    calls.clear()
    _clock(monkeypatch, noon.replace(hour=15, minute=31))                 # after the close: applied, collector restarted
    s = client.get("/api/status").json()
    assert s["pending"] is None and s["settings"]["risk_per_trade_pct"] == 50 and calls == ["stop", "start"]
    assert client.get("/api/paper").json()["settings"]["use_track_record"] is False
    _clock(monkeypatch, noon)
    client.post("/api/settings", json={"capital": 100000, "risk_per_trade_pct": 60, "daily_max_loss_pct": 99})
    assert client.get("/api/paper").json()["pending"]
    assert client.post("/api/settings/pending/cancel").json()["cancelled"] is True
    assert client.get("/api/paper").json()["pending"] is None


def test_build_button(client, monkeypatch):
    from webapp import server

    class P:
        pid = os.getpid()
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: P())
    r = client.post("/api/plan/build").json()
    assert r["started"]
    assert client.get("/api/status").json()["plan"]["running"] is True
    assert client.post("/api/plan/build").json()["started"] is False      # no double builds


def test_collector_buttons(client, monkeypatch):
    from algotrade import backend
    calls = []
    monkeypatch.setattr(backend, "start", lambda: calls.append("start"))
    monkeypatch.setattr(backend, "stop", lambda: calls.append("stop"))
    client.post("/api/collector/restart")
    assert calls == ["stop", "start"]
    assert client.post("/api/collector/explode").status_code == 400


def test_logs_and_glossary(client):
    rows = client.get("/api/logs").json()["rows"]
    assert rows and rows[0]["time"] >= rows[-1]["time"]
    g = client.get("/api/glossary").json()
    assert "PCR (put-call ratio)" in g["glossary"] and g["grades"]["A"][0] == "Strong"


def test_health_check_on_fake_groww(home):  # noqa: F811
    from mockgroww import FakeFeed, MockGroww

    from algotrade.health import run_checks
    rows = {r["name"]: r for r in run_checks(MockGroww(), feed_seconds=0.3, feed_cls=FakeFeed)}
    for name in ("Login to Groww", "Instrument list", "Live prices (LTP)", "Daily candles (for the next-day plan)",
                 "Option chain (OI, PCR, option prices)"):
        assert rows[name]["status"] == "ok", rows[name]
    assert rows["Streaming price feed"]["status"] in ("ok", "warn")
    bad = {r["name"]: r for r in run_checks(MockGroww(forbid_market_data=True), feed_seconds=0.1, feed_cls=FakeFeed)}
    assert bad["Daily candles (for the next-day plan)"]["status"] == "fail" and "Free Trial" in bad["Daily candles (for the next-day plan)"]["fix"]


def test_early_movers_in_live_and_track_record(home, monkeypatch):  # noqa: F811
    """Live prices carry each moving stock's early mover score; the status poll carries today's 🚀 flags (for
    the pop-up on any tab); the Track record has the score's test on past days."""
    import demo_home
    from webapp import server

    monkeypatch.setenv("ALGOTRADE_HOME", str(home))
    monkeypatch.setenv("ALGOTRADE_NO_AUTOSTART", "1")
    at = demo_home.build(home, fast=True, early=True)
    _clock(monkeypatch, at)
    monkeypatch.setattr(server.backend, "running_pid", lambda: 4242)
    server._stores.clear()
    with TestClient(server.app) as c:
        L = c.get("/api/live").json()
        bel = next(p for p in L["prices"] if p["symbol"] == "BEL")
        assert bel["early"]["flag"] and bel["early"]["dir"] == "UP" and bel["early"]["score"] >= 70 and bel["early"]["why"]
        assert L["early"]["flag_score"] == 70 and any(f["symbol"] == "BEL" for f in L["early"]["flagged"])
        st = c.get("/api/status").json()
        assert {f["symbol"] for f in st["early"]["flagged"]} >= {"BEL", "TATASTEEL"}
        t = c.get("/api/early-test").json()
        assert t["status"]["state"] == "done" and t["meta"]["days"] == 20 and t["meta"]["summary"]["rows"] > 0
        assert t["rule"]["weights"]["volume"] == 25
        assert c.get("/api/logs").status_code == 200
    server._stores.clear()


def test_early_test_button(client, monkeypatch):
    from webapp import server

    class P:
        pid = 4321
    seen = {}
    monkeypatch.setattr(server.subprocess, "Popen", lambda args, **k: seen.setdefault("args", args) and P())
    r = client.post("/api/early-test/run", json={"days": 30}).json()
    assert r["started"] and seen["args"][-3:] == ["algotrade.backtest_early", "--days", "30"]
    t = client.get("/api/early-test").json()
    assert t["status"]["state"] in ("running", "stopped") and t["has_download"] is False
    # "Re-score last download": only with a download to re-score
    from algotrade import backtest_early as be
    (server.data_dir() / be.STATUS_FILE).unlink()
    seen.clear()
    client.post("/api/early-test/run", json={"days": 30, "reuse": True})
    assert seen["args"][-2:] == ["--days", "30"]
    (server.data_dir() / be.CACHE_FILE).write_bytes(b"x")
    (server.data_dir() / be.STATUS_FILE).unlink()
    seen.clear()
    client.post("/api/early-test/run", json={"days": 30, "reuse": True})
    assert seen["args"][-1] == "--reuse" and client.get("/api/early-test").json()["has_download"] is True


def test_paper_trades_page(client, monkeypatch):
    """🧾 Paper trades: today's open trade with its stop moved, closed and skipped alerts, all trades so far,
    the rules, and saving new rules (which restarts the collector)."""
    import demo_home
    from mockgroww import MockGroww

    from algotrade import backend
    from algotrade import config as cfgmod
    from webapp import server

    demo_home.paper_demo(server.store(), cfgmod.load_config(), client.demo_at, MockGroww())
    p = client.get("/api/paper").json()
    assert p["enabled"] and len(p["rules"]) >= 8 and p["limits"]["risk_per_trade"] == 1000
    d = p["day"]
    assert d["is_today"] and d["day"] == client.demo_at.date().isoformat() and d["trades"] == 2
    assert len(d["open"]) == 1 and d["open"][0]["stop_kind"] in ("break-even stop", "trailing stop")
    assert d["closed"][0]["reason"] == "stop-loss" and d["closed"][0]["net"] < 0         # the loss is shown
    codes = {s["code"] for s in d["skipped"]}
    assert d["stopped"] and "2 of 2" in d["stopped"] and "max_trades" in codes
    assert "late" in codes or client.demo_at.time() < dtime(15, 0)      # a demo before 3 PM may have no alert after 2:30
    h = p["history"]
    assert h["trades"] >= 5 and h["losses"] >= 2 and h["wins"] >= 2 and len(h["equity"]) == h["trades"]
    assert {x["code"] for x in h["skip_reasons"]} >= {"level", "lot_risk"}
    s = client.get("/api/status").json()["paper"]
    assert s["today"] == 2 and s["open"] == 1 and s["last"]["option"]
    ev = s["events"]                                   # today's moments, for the popups
    assert [e["time"] for e in ev] == sorted(e["time"] for e in ev) and len({e["key"] for e in ev}) == len(ev)
    assert [e["type"] for e in ev].count("open") == 2 and [e["type"] for e in ev].count("close") == 1
    assert {e["type"] for e in ev} & {"booked", "breakeven"}              # the open trade passed +1R
    taken = next(e for e in ev if e["type"] == "open")
    assert taken["option"] and taken["entry"] > taken["stop"] > 0 and taken["lot_cost"] > 0 and taken["lot_loss"] > 0
    assert taken["sell_why"] == "target" and taken["sell_at"] == taken["target"] and taken["protect_at"] > taken["entry"]
    assert client.get("/api/paper/test").json()["state"] == "no_alert_test"

    calls = []
    monkeypatch.setattr(backend, "running_pid", lambda: 4242)
    monkeypatch.setattr(backend, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(backend, "start", lambda: calls.append("start"))
    o = d["open"][0]
    assert o["premium"] > 0 and o["qty"] == o["lots"] * o["lot_size"] and o["expiry"]           # every detail of a trade
    assert o["sell_at"] == o["target"] and o["protect_words"] == "+1R"
    _clock(monkeypatch, client.demo_at.replace(hour=16, minute=0))      # after the close: new rules apply at once
    r = client.post("/api/paper/settings", json={"paper_levels": ["ORB", "MOVE"], "paper_trail_r": 0,
                                                 "max_trades_per_day": 3, "paper_last_entry": "13:5",
                                                 "paper_max_cost_r": 0.2, "paper_max_lots": 4,
                                                 "paper_again_after_win": False, "paper_protect_rupees": 500}).json()
    assert r["saved"] and r["restarted"] and calls == ["stop", "start"]
    assert r["settings"]["levels"] == ["ORB", "MOVE"] and r["settings"]["trail_r"] == 0 and r["settings"]["last_entry"] == "13:05"
    assert client.get("/api/paper").json()["limits"]["max_trades"] == 3
    assert r["settings"]["max_cost_r"] == 0.2 and r["settings"]["max_lots"] == 4
    assert r["settings"]["again_after_win"] is False and not any("again once" in x for x in r["rules"])
    assert r["settings"]["protect_rupees"] == 500 and any("₹500 up after slippage" in x for x in r["rules"])
    assert client.post("/api/paper/settings", json={"paper_last_entry": "lunch"}).status_code == 400
    assert client.post("/api/paper/settings", json={"max_trades_per_day": 0}).status_code == 422
