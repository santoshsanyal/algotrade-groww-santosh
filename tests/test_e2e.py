"""End-to-end checks against a realistic fake Groww (tests/mockgroww.py).

Covers the next-day plan build (every output table), failure modes (no plan access, no option-chain access,
rate limits, no MCX), the live collector (feed -> candles -> breakout -> trade card), risk sizing from the
saved settings. The web dashboard is covered in test_web.py.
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
    assert mrf["qty"] >= 1 and "fits_capital" not in shares.columns       # costly shares are sized, never hidden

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
    totals = []
    for capital, risk in ((10000, 3.0), (500000, 1.0)):
        cfg, store, _ = build(home, capital=capital, risk=risk)
        _, _, fno, shares, _ = store.latest_plan()
        budget = capital * risk / 100
        assert (shares["qty"] >= 1).all()
        # a stop-loss costs about the risk budget; only a single share may risk more
        assert ((shares["risk_rupees"] <= budget + 1) | (shares["qty"] == 1)).all(), (capital, shares[["symbol", "risk_rupees"]])
        assert "fits_capital" not in fno.columns and fno["est_lot_cost"].notna().any()
        totals.append(shares["qty"].sum())
    assert totals[1] > totals[0]
    # changing the settings later re-sizes the saved plan without a rebuild (what the dashboard shows)
    from algotrade.prep import resize_plan
    config.save_settings(10000, 3.0, 5.0)
    f2, s2 = resize_plan(fno, shares, config.load_config())
    assert ((s2["risk_rupees"] <= 301) | (s2["qty"] == 1)).all() and s2["qty"].sum() < shares["qty"].sum()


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


def test_zero_price_candles_do_not_drop_stocks_or_wreck_the_track_record(home):
    """Real-account bug: F&O stocks vanished from the plan and the track record showed −6.5R per trade."""
    _, store, _ = build(home, MockGroww(zero_candles=True))
    _, _, fno, shares, track = store.latest_plan()
    assert set(fno["underlying"]) == {s for s, v in STOCKS.items() if v[2]} | set(INDICES)
    assert {"RELIANCE", "SBIN", "MRF"} <= set(shares["symbol"])
    trades = store.plan_table("plan_trades")
    assert trades["r"].min() > -4 and abs(trades["r"].mean()) < 1.5
    assert (store.load_daily("RELIANCE")[["open", "close"]] > 0).all().all()


def test_short_cache_is_refilled(home):
    cfg, store, g = build(home)
    store.conn.execute("DELETE FROM daily_candles WHERE symbol='RELIANCE' AND date < date('now', '-40 days')")
    store.conn.commit()
    assert len(store.load_daily("RELIANCE")) < 60
    prep.run(g, store, cfg, RateLimiter(FAST["per_sec"], FAST["per_min"]))
    assert len(store.load_daily("RELIANCE")) > 200
    assert "RELIANCE" in set(store.latest_plan()[2]["underlying"])


def test_skip_reasons_and_diagnostic_report(home):
    from algotrade.diagnose import report
    cfg, store, g = build(home)
    sk = store.plan_table("plan_skips")
    assert {"ILLIQUID"} <= set(sk["symbol"]) and sk["reason"].str.contains("cr a day").any()
    mood = store.latest_mood()
    assert mood["stats"]["fno_underlyings"] == 13 and mood["stats"]["skips_by_reason"]
    text = report(g, store, cfg, live=True)
    for must in ("Last plan", "Why symbols are missing", "Cached daily history", "F&O universe: 13", "RELIANCE (NSE-RELIANCE)"):
        assert must in text, must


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
