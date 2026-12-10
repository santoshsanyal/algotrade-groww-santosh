"""End-to-end checks against a realistic fake Groww (tests/mockgroww.py).

Covers the next-day plan build (every output table), failure modes (no plan access, no option-chain access,
rate limits, no MCX), the live collector (feed -> candles -> breakout -> trade card), risk sizing from the
saved settings, and every dashboard tab via Streamlit's AppTest.
"""
import json
import re
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from mockgroww import INDICES, STOCKS, FakeFeed, MockGroww  # noqa: E402

import algotrade.config as config  # noqa: E402
from algotrade import prep  # noqa: E402
from algotrade.ratelimit import RateLimiter  # noqa: E402
from algotrade.storage import Store  # noqa: E402
from algotrade.timeutil import IST, now_ist  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
FAST = dict(per_sec=10**6, per_min=10**7)


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A throwaway project folder: config.yaml copied, all data/ paths redirected there."""
    text = (REPO / "config.yaml").read_text()
    # a shorter track record keeps the tests quick; everything else is the real config
    text = re.sub(r"backtest_symbols: *\d+", "backtest_symbols: 4", text)
    text = re.sub(r"backtest_days: *\d+", "backtest_days: 15", text)
    (tmp_path / "config.yaml").write_text(text)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    from algotrade import backend, live
    monkeypatch.setattr(live, "ROOT", tmp_path)
    monkeypatch.setattr(backend, "DATA", tmp_path / "data")
    monkeypatch.setattr(backend, "PID", tmp_path / "data" / "collector.pid")
    monkeypatch.setattr(backend, "LOG", tmp_path / "data" / "collector.log")
    return tmp_path


def build(home, groww=None, capital=None, risk=None):
    if capital:
        config.save_settings(capital, risk or 3.0, 5.0)
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    groww = groww or MockGroww()
    prep.run(groww, store, cfg, RateLimiter(FAST["per_sec"], FAST["per_min"]))
    return cfg, store, groww


def status(home):
    return json.loads((home / "data" / "prep_status.json").read_text())


# ---- next-day plan ------------------------------------------------------------
def test_plan_build_full(home):
    cfg, store, _ = build(home)
    assert status(home)["state"] == "done"
    pdate, built, fno, shares, track = store.latest_plan()
    assert pdate == prep.plan_date_for(now_ist()).isoformat()

    # F&O: every index (NSE + BSE SENSEX) and every F&O stock, with OI, futures and levels
    fno_stocks = {s for s, v in STOCKS.items() if v[2]}
    assert set(fno["underlying"]) == fno_stocks | set(INDICES)
    for col in ("pcr", "call_oi_wall", "put_oi_wall", "max_pain", "call_oi", "put_oi", "futures_buildup",
                "buy_ce_above", "ce_exit_if_below", "ce_spot_target", "buy_pe_below", "pe_exit_if_above", "reasons"):
        assert fno[col].notna().all(), col
    # mock puts the biggest call OI 4 strikes above ATM and the biggest put OI 3 below
    n = fno.set_index("underlying").loc["NIFTY"]
    assert n["put_oi_wall"] < n["close"] < n["call_oi_wall"]
    assert (fno["ce_exit_if_below"] < fno["buy_ce_above"]).all() and (fno["buy_ce_above"] < fno["ce_spot_target"]).all()
    assert (fno["pe_spot_target"] < fno["buy_pe_below"]).all() and (fno["buy_pe_below"] < fno["pe_exit_if_above"]).all()
    # the grade always matches the score that is shown
    from algotrade.analysis import grade_for
    assert all(grade_for(s) == g for s, g in zip(fno["score"], fno["grade"]))
    assert all(grade_for(s) == g for s, g in zip(shares["score"], shares["grade"]))

    # shares: stocks and ETFs, no indices, no penny/illiquid
    syms = set(shares["symbol"])
    assert {"PENNY", "ILLIQUID", "NIFTY", "BANKNIFTY", "SENSEX"}.isdisjoint(syms)
    assert {"SMALLCO", "MIDCO", "NEWLIST", "RELIANCE"} <= syms      # SMALLCO had no LTP reply, NEWLIST 70 days only
    typ = shares.set_index("symbol")["type"]
    assert set(typ[["NIFTYBEES", "GOLDBEES", "BANKBETA"]]) == {"ETF"}
    assert (typ == "Stock").sum() >= 10
    mrf = shares.set_index("symbol").loc["MRF"]
    assert mrf["qty"] == 0 and mrf["fits_capital"] == "no" and "capital" in mrf["note"]

    # commodities, mood, track record
    com = store.plan_table("plan_commodities")
    assert set(com["commodity"]) == {"CRUDEOIL", "GOLD", "SILVERMIC"}
    mood = store.latest_mood()
    assert 0 <= mood["value"] <= 100 and mood["zone"] and mood["advice"]
    comps = {c["component"] for c in mood["components"]}
    assert "India VIX (fear index)" in comps and "NIFTY put-call ratio" in comps
    assert mood["stats"]["failed_download"] == 0 and mood["stats"]["low_turnover"] >= 1
    assert not track.empty and track["signals"].sum() > 0


def test_risk_sizing_follows_saved_settings(home):
    for capital, risk in ((10000, 3.0), (50000, 1.0)):
        cfg, store, _ = build(home, capital=capital, risk=risk)
        _, _, fno, shares, _ = store.latest_plan()
        budget = capital * risk / 100
        take = shares[shares["qty"] > 0]
        assert not take.empty
        assert (take["risk_rupees"] <= budget + 1).all(), (capital, take[["symbol", "risk_rupees"]])
        assert (take["capital_used"] <= capital).all()
        # F&O: a lot "fits" only when its estimated cost is within the premium limit
        lim = capital * cfg["risk"]["max_premium_pct_of_capital"] / 100
        known = fno[fno["est_lot_cost"].notna()]
        assert ((known["est_lot_cost"] <= lim) == (known["fits_capital"] == "yes")).all()
    assert cfg["capital"] == 50000
    # changing the settings later re-sizes the saved plan without a rebuild (what the dashboard shows)
    from algotrade.prep import resize_plan
    config.save_settings(10000, 3.0, 5.0)
    small = config.load_config()
    f2, s2 = resize_plan(fno, shares, small)
    t2 = s2[s2["qty"] > 0]
    assert (t2["risk_rupees"] <= 300 + 1).all() and (t2["capital_used"] <= 10000).all()
    assert s2["qty"].sum() < shares["qty"].sum()
    assert (s2.set_index("symbol").loc["MRF", "fits_capital"] == "no")
    lim = 10000 * small["risk"]["max_premium_pct_of_capital"] / 100
    k = f2[f2["est_lot_cost"].notna()]
    assert ((k["est_lot_cost"] <= lim) == (k["fits_capital"] == "yes")).all()


def test_card_sizing_follows_settings(home):
    from algotrade.breakout import Breakout, make_card

    chain = pd.DataFrame([dict(strike=24500, side="CE", trading_symbol="NIFTY24500CE", ltp=100.0, delta=0.5)])
    b = Breakout(datetime(2026, 12, 10, 10, 0, tzinfo=IST), "NIFTY", "UP", "ORB", 24480, 24500, 20, 24440)
    small = make_card(b, chain, 65, config.load_config())
    config.save_settings(100000, 2.0, 5.0)
    big = make_card(b, chain, 65, config.load_config())
    # premium stop = 100 - 0.5*60 = 70 -> risk 30*65 = 1950 per lot
    assert small.status == "TAKE" and small.lots == 1 and "per-trade risk setting" in small.reason   # 1950 > 300
    assert big.status == "TAKE" and big.lots == 1 and "Note" not in big.reason                       # budget 2000
    assert big.risk_rupees <= 100000 * 0.02


def test_plan_without_option_chain_access(home):
    build(home, MockGroww(forbid_chain=True))
    assert status(home)["state"] == "done"
    _, _, fno, shares, _ = Store(home / "data" / "market.db").latest_plan()
    assert len(fno) == len(INDICES) + sum(v[2] for v in STOCKS.values())
    assert fno["pcr"].isna().all() and fno["oi_view"].str.startswith("OI not available").all()
    assert fno["futures_buildup"].notna().all() and not shares.empty


def test_plan_survives_rate_limits(home):
    g = MockGroww(rate_limit_every=5)
    build(home, g)
    st = status(home)
    assert st["state"] == "done" and "had no data" not in st["message"]


def test_plan_without_mcx(home):
    _, store, _ = build(home, MockGroww(mcx=False))
    assert status(home)["state"] == "done" and store.plan_table("plan_commodities").empty


def test_plan_free_trial_message(home):
    with pytest.raises(RuntimeError):
        build(home, MockGroww(forbid_market_data=True))
    st = status(home)
    assert st["state"] == "failed" and "Free Trial" in st["message"]


def test_second_build_uses_cache(home):
    _, _, g1 = build(home)
    _, _, g2 = build(home)
    assert status(home)["state"] == "done"
    assert g2.calls["hist"] < g1.calls["hist"]          # first run fetched 2 windows for F&O symbols


# ---- live collector ------------------------------------------------------------
class SyncThread:
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def collector(home, monkeypatch):
    import threading

    from algotrade import live

    def make(feed_fails=False, **kw):
        FakeFeed.fail = feed_fails
        g = MockGroww(**kw)
        monkeypatch.setattr(live, "get_client", lambda: g)
        monkeypatch.setattr(live, "threading", types.SimpleNamespace(Thread=SyncThread, Event=threading.Event))
        monkeypatch.setitem(sys.modules, "growwapi", types.SimpleNamespace(GrowwFeed=FakeFeed))
        c = live.Collector(config.load_config())
        c.start_feed()
        return c, g
    return make


def _ticks(feed, start, prices, exchange="NSE", token="NIFTY", index=True):
    for i, p in enumerate(prices):
        ts = int((start + timedelta(minutes=i)).timestamp() * 1000)
        (feed.push_index if index else feed.push_ltp)(exchange, token, ts, p)


def _orb_path(spot):
    # 15 quiet minutes (opening range), 15 more quiet, then a clean push above the range, then one more tick
    quiet = [spot + (i % 3 - 1) * spot * 0.0004 for i in range(30)]
    return quiet + [spot * 1.004] * 5 + [spot * 1.0045]


def test_collector_feed_to_breakout_card(collector):
    c, g = collector()
    feed = FakeFeed.last
    assert len(feed.subs["index"]) == len(INDICES) and len(feed.subs["ltp"]) == sum(v[2] for v in STOCKS.values())
    assert {"exchange": "BSE", "segment": "CASH", "exchange_token": "1"} in feed.subs["index"]       # SENSEX
    assert {"exchange": "NSE", "segment": "CASH", "exchange_token": "NIFTY"} in feed.subs["index"]   # per Groww docs
    spot = float(g.series["NIFTY"]["close"].iloc[-1])
    start = now_ist().replace(hour=9, minute=15, second=0, microsecond=0)
    _ticks(feed, start, _orb_path(spot))
    det = c.detectors["NIFTY"]
    assert det.prev_day_high is not None                        # backfilled from daily candles
    assert not c.store.query("SELECT * FROM candles_1m WHERE symbol='NIFTY'").empty
    sig = c.store.query("SELECT * FROM signals")
    assert len(sig) >= 1, "breakout above the opening range should give a card"
    s = sig.iloc[0]
    assert s["underlying"] == "NIFTY" and s["action"] == "BUY CE" and s["trading_symbol"].endswith("CE")
    assert s["stop_loss"] < s["entry"] < s["target"]
    cfg = config.load_config()
    budget = cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100
    assert s["lots"] >= 1 and (s["risk_rupees"] <= budget + 1 or "per-trade risk setting" in s["reason"])


def test_collector_stock_ticks_and_bse(collector):
    c, g = collector()
    feed = FakeFeed.last
    tok = str(1000 + list(STOCKS).index("RELIANCE") + 1)
    start = now_ist().replace(hour=9, minute=15, second=0, microsecond=0)
    _ticks(feed, start, [1300 + i * 0.1 for i in range(8)], token=tok, index=False)
    _ticks(feed, start, [81000 + i for i in range(8)], exchange="BSE", token="1")
    syms = set(c.store.query("SELECT DISTINCT symbol FROM candles_1m")["symbol"])
    assert {"RELIANCE", "SENSEX"} <= syms


def test_collector_without_chain_access_still_reports_breakout(collector, caplog):
    c, g = collector(forbid_chain=True)
    c.gate.hit("option chain", Exception("Access Forbidden"))   # what chain_loop does on the first refusal
    spot = float(g.series["NIFTY"]["close"].iloc[-1])
    start = now_ist().replace(hour=9, minute=15, second=0, microsecond=0)
    with caplog.at_level("WARNING"):
        _ticks(FakeFeed.last, start, _orb_path(spot))
    assert any("BREAKOUT: NIFTY broke above" in m for m in caplog.messages)
    assert c.store.query("SELECT * FROM signals").empty


def test_collector_polls_prices_when_feed_is_down(collector, caplog):
    with caplog.at_level("WARNING"):
        c, g = collector(feed_fails=True)
    FakeFeed.fail = False
    assert not c.feed_ok and any("polling" in m for m in caplog.messages)
    n = c.poll_prices_once()
    assert n == len(c.universe)                                   # every index and F&O stock got a price
    assert {"NIFTY", "SENSEX", "RELIANCE"} <= set(c.last_tick)
    assert c.poll_prices_once() == 0                              # fresh prices are not polled again


def test_collector_builds_plan_after_close(collector, monkeypatch):
    from algotrade import live
    c, g = collector()
    after = now_ist().replace(hour=15, minute=40)
    while after.weekday() >= 5:
        after -= timedelta(days=1)
    monkeypatch.setattr(live, "now_ist", lambda: after)
    c.maybe_build_plan()
    pd_, built, fno, shares, _ = c.store.latest_plan()
    assert pd_ and not fno.empty and not shares.empty
    calls = g.calls["hist"]
    c.maybe_build_plan()                                          # already built: no second build
    assert g.calls["hist"] == calls
    during = after.replace(hour=11)
    monkeypatch.setattr(live, "now_ist", lambda: during)
    c.store.conn.execute("DELETE FROM plan_meta")
    c.maybe_build_plan()                                          # never during market hours
    assert g.calls["hist"] == calls


def test_collector_polls_chain(collector):
    c, g = collector()
    r = c.universe[c.universe["underlying"] == "SENSEX"].iloc[0]
    c.poll_chain("SENSEX", r["nearest_expiry"])
    cs = c.store.query("SELECT * FROM chain_summary")
    assert list(cs["underlying"]) == ["SENSEX"] and cs["pcr"].notna().all()


# ---- dashboard -------------------------------------------------------------------
def _app(home, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("ALGOTRADE_NO_AUTOSTART", "1")
    at = AppTest.from_file(str(REPO / "dashboard" / "app.py"), default_timeout=60)
    return at


def _texts(at):
    out = []
    for kind in ("markdown", "caption", "info", "success", "warning", "error", "subheader", "metric", "expander"):
        for el in getattr(at, kind):
            out.append(str(getattr(el, "value", "") or getattr(el, "label", "")))
    return "\n".join(out)


def test_dashboard_empty_project(home, monkeypatch):
    at = _app(home, monkeypatch).run()
    assert not at.exception, at.exception
    t = _texts(at)
    assert "No plan built yet" in t and "Waiting for the first option chain" in t


def test_dashboard_every_tab_with_data(home, monkeypatch):
    cfg, store, g = build(home)
    # live data: a chain snapshot, candles and a signal from today
    c_row = store.query("SELECT * FROM chain_summary")
    if c_row.empty:
        from algotrade.optionchain import chain_to_frame, summary, window
        spot, df = chain_to_frame(g.get_option_chain("NSE", "NIFTY", g.expiry.isoformat()))
        df = window(df, spot, 10)
        store.chain(now_ist().isoformat(), "NIFTY", g.expiry.isoformat(), summary(df, spot), df)
    from algotrade.breakout import Breakout, make_card
    from algotrade.candles import Candle
    from algotrade.optionchain import chain_to_frame
    t0 = now_ist().replace(hour=10, minute=0, second=0, microsecond=0)
    for i in range(5):
        store.candle("NIFTY", Candle(t0 + timedelta(minutes=i), 24500, 24510, 24490, 24505 + i))
    spot, ch = chain_to_frame(g.get_option_chain("NSE", "NIFTY", g.expiry.isoformat()))
    card = make_card(Breakout(t0, "NIFTY", "UP", "ORB", spot - 20, spot, 15, spot - 40), ch, 65, cfg)
    store.signal(card.as_dict())
    backend_log = home / "data" / "collector.log"
    backend_log.write_text("2026-12-10 10:00:00,000 INFO Live prices: 100 updates for 13 symbols in the last 5 minutes.\n"
                           f"2026-12-10 10:05:00,000 WARNING SIGNAL: BUY CE {card.trading_symbol} near ₹1\n")

    at = _app(home, monkeypatch).run()
    assert not at.exception, at.exception
    t = _texts(at)
    for must in ("Plan for", "Market mood", "Why it's recommended", "Live trade alerts today",
                 "Market scanner", "Option chain", "Track record", "OI"):
        assert must in t, must
    assert "ETFs (index" in t and "MCX commodity" in t and "CRUDEOIL" in t
    assert "MRF: buy" not in t.split("## 🎯 Options")[1].split("## 🧺 ETFs")[0].split("## 🏦 Shares")[1]   # top picks only list affordable shares
    # shares sub-tab: switch between stocks and ETFs; chart a symbol; live underlying selector
    for r in at.radio:
        for opt in r.options:
            r.set_value(opt)
            at.run()
            assert not at.exception, (r.label, opt, at.exception)
    for sb in at.selectbox:
        if sb.options:
            sb.set_value(sb.options[-1])
            at.run()
            assert not at.exception, (sb.label, at.exception)
    for sl in at.slider:
        sl.set_value(sl.max)
        at.run()
        assert not at.exception, (sl.label, at.exception)


def test_dashboard_settings_save(home, monkeypatch):
    build(home)
    at = _app(home, monkeypatch).run()
    assert not at.exception
    nums = {n.label: n for n in at.number_input}
    nums["Trading capital (₹)"].set_value(25000)
    nums["Max risk per trade (% of capital)"].set_value(2.0)
    next(b for b in at.button if b.label == "Save").click()
    at.run()
    assert not at.exception, at.exception
    saved = json.loads((home / "data" / "settings.json").read_text())
    assert saved["capital"] == 25000 and saved["risk_per_trade_pct"] == 2.0
    cfg = config.load_config()
    assert cfg["capital"] == 25000 and cfg["risk"]["risk_per_trade_pct"] == 2.0
    assert "Capital ₹25,000" in _texts(at) and "risk per trade ₹500" in _texts(at)


def test_dashboard_failed_and_running_build_states(home, monkeypatch):
    import os
    import time

    (home / "data").mkdir(exist_ok=True)
    sf = home / "data" / "prep_status.json"
    sf.write_text(json.dumps({"state": "failed", "message": "boom"}))
    at = _app(home, monkeypatch).run()
    assert not at.exception and "Plan build failed: boom" in _texts(at)

    # a build whose process died: say so instead of spinning forever
    sf.write_text(json.dumps({"state": "running", "message": "x", "pid": 2 ** 22 + 12345, "updated": now_ist().isoformat()}))
    at = _app(home, monkeypatch).run()
    assert not at.exception and "stopped unexpectedly" in _texts(at)

    # a live build: progress bar, then the page schedules a refresh (time.sleep -> rerun)
    sf.write_text(json.dumps({"state": "running", "message": "Downloading daily data (5/20)", "done": 5, "total": 20,
                              "pid": os.getpid(), "updated": now_ist().isoformat()}))

    class Refresh(Exception):
        pass

    real_sleep = time.sleep

    def no_sleep(s):
        if s >= 5:            # the page's refresh wait; AppTest's own polling sleeps stay real
            raise Refresh(s)
        real_sleep(s)
    monkeypatch.setattr(time, "sleep", no_sleep)
    at = _app(home, monkeypatch).run()
    assert at.exception and "10" in str(at.exception[0].value)          # it asked to refresh in 10 s
    def walk(node):
        yield node
        for ch in getattr(node, "children", {}).values():
            yield from walk(ch)
    bars = [n for n in walk(at._tree[0]) if getattr(n, "type", "") == "progress"]
    assert bars and "Downloading daily data (5/20)" in bars[0].proto.text
