"""The web dashboard's API, on demo data built from the fake Groww."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_e2e import home  # noqa: E402,F401  (fixture)

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client(home, monkeypatch):  # noqa: F811
    import demo_home

    monkeypatch.setenv("ALGOTRADE_HOME", str(home))
    monkeypatch.setenv("ALGOTRADE_NO_AUTOSTART", "1")
    text = (home / "config.yaml").read_text()
    demo_home.build(home, fast=True)
    (home / "config.yaml").write_text(text)
    from webapp import server
    server._stores.clear()
    with TestClient(server.app) as c:
        yield c
    server._stores.clear()


def test_pages_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "AlgoTrade" in r.text and "app.js" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/lightweight-charts.standalone.production.js").status_code == 200


def test_status(client):
    s = client.get("/api/status").json()
    assert s["plan"]["plan_date"] and s["collector"]["running"] is False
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


def test_symbol_drilldown(client):
    d = client.get("/api/symbol/NIFTY").json()
    assert len(d["daily"]) >= 200 and d["daily"][-1]["ema20"] and d["fno"]["underlying"] == "NIFTY"
    assert d["chain"] and d["chain_summary"] and d["intraday"] and d["signals"] and d["analysis"]["score"] is not None
    s = client.get("/api/symbol/reliance").json()          # case-insensitive
    assert s["share"]["symbol"] == "RELIANCE" and s["fno"]
    c = client.get("/api/symbol/CRUDEOIL").json()
    assert c["commodity"] and len(c["daily"]) > 50
    assert client.get("/api/symbol/NOPE").status_code == 404


def test_live(client):
    L = client.get("/api/live").json()
    assert len(L["signals"]) == 2 and {s["action"] for s in L["signals"]} == {"BUY CE", "BUY PE"}
    assert len(L["scanner"]) >= 7 and all(p["change_pct"] is not None for p in L["prices"])


def test_settings_resize_plan_and_restart(client, monkeypatch):
    from algotrade import backend
    calls = []
    monkeypatch.setattr(backend, "running_pid", lambda: 4242)
    monkeypatch.setattr(backend, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(backend, "start", lambda: calls.append("start"))
    before = {r["symbol"]: r["qty"] for r in client.get("/api/plan").json()["shares"]}
    r = client.post("/api/settings", json={"capital": 500000, "risk_per_trade_pct": 1, "daily_max_loss_pct": 3}).json()
    assert r["saved"] and r["restarted"] and calls == ["stop", "start"] and r["settings"]["risk_per_trade"] == 5000
    after = {x["symbol"]: x for x in client.get("/api/plan").json()["shares"]}
    assert sum(x["qty"] for x in after.values()) > 3 * sum(before.values())
    assert all(x["risk_rupees"] <= 5000 + x["risk_per_share"] or x["qty"] == 1 for x in after.values())
    assert client.post("/api/settings", json={"capital": -1, "risk_per_trade_pct": 1, "daily_max_loss_pct": 3}).status_code == 422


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
