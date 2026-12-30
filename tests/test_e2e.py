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
from mockgroww import INDICES, SERIES, STOCKS, FakeFeed, MockGroww  # noqa: E402

import algotrade.config as config  # noqa: E402
from algotrade import prep  # noqa: E402
from algotrade.ratelimit import RateLimiter  # noqa: E402
from algotrade.storage import Store  # noqa: E402
from algotrade.timeutil import IST, is_trading_day, now_ist, prev_trading_day  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
FAST = dict(per_sec=10**6, per_min=10**7)
NSE_INDICES = {k for k, v in INDICES.items() if v[0] == "NSE"}
FNO_STOCKS = {s for s, v in STOCKS.items() if v[2]}
ALL_ON = dict(include_etfs=True, include_sme=True, include_bse_indices=True, commodities=True)


def trading_day():
    """Today if it is an NSE trading day, else the last one (so tick tests work on weekends and holidays)."""
    d = now_ist().date()
    return d if is_trading_day(d) else prev_trading_day(d)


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


def build(home, groww=None, capital=None, risk=None, **switches):
    if capital or switches:
        config.save_settings(capital or 100000, risk or 1.0, 5.0, **switches)
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    groww = groww or MockGroww()
    prep.run(groww, store, cfg, RateLimiter(FAST["per_sec"], FAST["per_min"]))
    return cfg, store, groww


def status(home):
    return json.loads((home / "data" / "prep_status.json").read_text())


# ---- next-day plan ------------------------------------------------------------
def test_default_plan_covers_every_nse_stock(home):
    """Default scope: every NSE stock (flagged, never dropped) and every NSE index / stock option; no BSE, MCX or ETFs."""
    cfg, store, _ = build(home)
    assert status(home)["state"] == "done"
    pdate, built, fno, shares, track = store.latest_plan()
    assert pdate == prep.plan_date_for(now_ist(), cfg).isoformat()
    assert set(fno["underlying"]) == FNO_STOCKS | NSE_INDICES                   # no SENSEX by default
    syms = set(shares["symbol"])
    etfs = {"NIFTYBEES", "GOLDBEES", "BANKBETA"}
    stocks = {s for s in STOCKS if s not in etfs and SERIES.get(s, "EQ") in ("EQ", "BE", "BZ")}
    not_rated = {"BRANDNEW", "SUSPENDED"}
    assert syms == stocks - not_rated, (syms ^ (stocks - not_rated))
    sh = shares.set_index("symbol")
    assert bool(sh.loc["PENNY", "penny"]) and bool(sh.loc["ILLIQUID", "low_liquidity"])          # flagged, kept
    assert not sh.loc["RELIANCE", ["penny", "low_liquidity", "t2t"]].astype(bool).any()
    assert bool(sh.loc["TTFSTOCK", "t2t"]) and "delivery only" in sh.loc["TTFSTOCK", "reasons"]
    if not sh.loc["TTFSTOCK", "action"].startswith("BUY"):
        assert sh.loc["TTFSTOCK", "action"].startswith("Watch")                  # no intraday shorting of T2T
    assert {"NIFTY", "BANKNIFTY", "SENSEX"}.isdisjoint(syms) and "EMBASSY" not in syms and "GOI2033" not in syms
    assert store.plan_table("plan_commodities").empty
    sk = store.plan_table("plan_skips").set_index("symbol")
    assert "price history" in sk.loc["BRANDNEW", "reason"] and "no trades since" in sk.loc["SUSPENDED", "reason"]
    st = store.latest_mood()["stats"]
    assert st["stocks_in_list"] == len(stocks) and st["share_rows"] == len(stocks) - 2
    assert st["low_liquidity"] >= 1 and st["penny"] >= 1 and st["too_short_history"] == 1 and st["stale"] == 1
    assert st["universe"] == {"exchange": "NSE", "include_etfs": False, "include_sme": False,
                              "include_bse_indices": False, "commodities": False}


def test_plan_build_full(home):
    """Everything switched on: NSE + BSE indices, ETFs, SME stocks and MCX commodities."""
    cfg, store, _ = build(home, **ALL_ON)
    assert status(home)["state"] == "done"
    pdate, built, fno, shares, track = store.latest_plan()

    # F&O: every index (NSE + BSE SENSEX) and every F&O stock, with OI, futures and levels
    assert set(fno["underlying"]) == FNO_STOCKS | set(INDICES)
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
    assert set(fno["underlying"]) == FNO_STOCKS | NSE_INDICES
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
    assert set(sk["symbol"]) == {"BRANDNEW", "SUSPENDED"}
    mood = store.latest_mood()
    groups = {x["reason"] for x in mood["stats"]["skips_by_reason"]}
    assert any("price history" in r for r in groups) and any("no trades since" in r for r in groups)
    assert mood["stats"]["fno_underlyings"] == len(FNO_STOCKS | NSE_INDICES)
    text = report(g, store, cfg, live=True)
    for must in ("Last plan", "Why symbols are missing", "Cached daily history",
                 f"F&O universe: {len(FNO_STOCKS | NSE_INDICES)}", "RELIANCE (NSE-RELIANCE)"):
        assert must in text, must


def test_plan_without_option_chain_access(home):
    build(home, MockGroww(forbid_chain=True))
    assert status(home)["state"] == "done"
    _, _, fno, shares, _ = Store(home / "data" / "market.db").latest_plan()
    assert len(fno) == len(FNO_STOCKS | NSE_INDICES)
    assert fno["pcr"].isna().all() and fno["oi_view"].str.startswith("OI not available").all()
    assert fno["futures_buildup"].notna().all() and not shares.empty


def test_plan_survives_rate_limits(home):
    g = MockGroww(rate_limit_every=5)
    build(home, g)
    st = status(home)
    assert st["state"] == "done" and "had no data" not in st["message"]


def test_plan_without_mcx(home):
    _, store, _ = build(home, MockGroww(mcx=False), commodities=True)     # switched on, but Groww has no MCX data
    assert status(home)["state"] == "done" and store.plan_table("plan_commodities").empty


def test_second_build_same_evening_reuses_fresh_data(home):
    """A symbol downloaded after the session's close isn't downloaded again (quick rebuilds)."""
    from algotrade import prep as P
    from algotrade.timeutil import last_settled_close
    cfg = config.load_config()
    store = Store(home / "data" / "market.db")
    g = MockGroww()
    sat = datetime.combine(trading_day(), datetime.min.time(), IST) + timedelta(hours=18)   # after the close
    lim = RateLimiter(FAST["per_sec"], FAST["per_min"])
    a = P.fetch_daily(g, store, "RELIANCE", "NSE-RELIANCE", sat, lim, True, "NSE", cfg)
    n = g.calls["hist"]
    b = P.fetch_daily(g, store, "RELIANCE", "NSE-RELIANCE", sat + timedelta(minutes=30), lim, True, "NSE", cfg)
    assert g.calls["hist"] == n and len(a) == len(b) > 200                 # no second download
    nxt = datetime.combine(prev_trading_day(sat.date() + timedelta(days=10)), datetime.min.time(), IST) + timedelta(hours=18)
    assert last_settled_close(nxt, cfg) > sat
    P.fetch_daily(g, store, "RELIANCE", "NSE-RELIANCE", nxt, lim, True, "NSE", cfg)
    assert g.calls["hist"] == n + 1                                         # a later session: one incremental call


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
class NoThread:
    """Background loops don't run in tests: each test drives the collector step by step."""

    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        pass


@pytest.fixture
def collector(home, monkeypatch):
    import threading

    from algotrade import live

    def make(feed_fails=False, bse=True, **kw):
        FakeFeed.fail = feed_fails
        if bse:
            config.save_settings(include_bse_indices=True)
        g = MockGroww(**kw)
        monkeypatch.setattr(live, "get_client", lambda: g)
        monkeypatch.setattr(live, "threading", types.SimpleNamespace(Thread=NoThread, Event=threading.Event,
                                                                     RLock=threading.RLock))
        monkeypatch.setitem(sys.modules, "growwapi", types.SimpleNamespace(GrowwFeed=FakeFeed))
        c = live.Collector(config.load_config())
        c.start_feed()
        return c, g
    return make


def at_open(minute=0):
    return datetime.combine(trading_day(), datetime.min.time(), IST) + timedelta(hours=9, minutes=15 + minute)


def _ticks(c, start, prices, exchange="NSE", token="NIFTY", index=True):
    feed = FakeFeed.last
    for i, p in enumerate(prices):
        ts = int((start + timedelta(minutes=i)).timestamp() * 1000)
        (feed.push_index if index else feed.push_ltp)(exchange, token, ts, p)
        c.pump_feed_once()
        c.drain()


def _orb_path(spot):
    # 15 quiet minutes (opening range), 15 more quiet, then a clean push above the range, then one more tick
    quiet = [spot + (i % 3 - 1) * spot * 0.0004 for i in range(30)]
    return quiet + [spot * 1.004] * 5 + [spot * 1.0045]


def test_collector_feed_to_breakout_card(collector):
    c, g = collector()
    feed = FakeFeed.last
    assert len(feed.subs["index"]) == len(INDICES) and len(feed.subs["ltp"]) == len(FNO_STOCKS)
    assert {"exchange": "BSE", "segment": "CASH", "exchange_token": "1"} in feed.subs["index"]       # SENSEX
    assert {"exchange": "NSE", "segment": "CASH", "exchange_token": "NIFTY"} in feed.subs["index"]   # per Groww docs
    spot = float(g.series["NIFTY"]["close"].iloc[-1])
    _ticks(c, at_open(), _orb_path(spot))
    det = c.detectors["NIFTY"]
    assert det.prev_day_high is not None                        # backfilled from daily candles
    assert not c.store.query("SELECT * FROM candles_1m WHERE symbol='NIFTY'").empty
    sig = c.store.query("SELECT * FROM signals WHERE kind != 'MOVE'")
    assert len(sig) >= 1, "breakout above the opening range should give a card"
    s = sig.iloc[0]
    assert s["kind"] == "ORB" and s["level"] > 0
    assert s["underlying"] == "NIFTY" and s["action"] == "BUY CE" and s["trading_symbol"].endswith("CE")
    assert s["stop_loss"] < s["entry"] < s["target"]
    cfg = config.load_config()
    budget = cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100
    assert s["lots"] >= 1 and (s["risk_rupees"] <= budget + 1 or "per-trade risk setting" in s["reason"])


def test_default_collector_watches_nse_only(collector):
    c, g = collector(bse=False)
    assert set(c.universe["exchange"]) == {"NSE"} and "SENSEX" not in set(c.universe["underlying"])


def test_collector_stock_ticks_and_bse(collector):
    c, g = collector()
    tok = str(1000 + list(STOCKS).index("RELIANCE") + 1)
    _ticks(c, at_open(), [1300 + i * 0.1 for i in range(8)], token=tok, index=False)
    _ticks(c, at_open(), [81000 + i for i in range(8)], exchange="BSE", token="1")
    syms = set(c.store.query("SELECT DISTINCT symbol FROM candles_1m")["symbol"])
    assert {"RELIANCE", "SENSEX"} <= syms


def test_feed_repeats_and_preopen_prices_make_no_candles(collector):
    c, g = collector()
    feed = FakeFeed.last
    pre = at_open(-10)                                          # 09:05, pre-open
    feed.push_index("NSE", "NIFTY", int(pre.timestamp() * 1000), 24000.0)
    assert c.pump_feed_once() == 1 and "NIFTY" in c.last_tick
    assert "NIFTY" not in c.builders5                           # pre-open prices don't start session candles
    ticks = c.ticks
    c.pump_feed_once()                                          # the feed still holds the same update
    assert c.ticks == ticks                                     # a repeat is not a new price


def test_collector_without_chain_access_still_reports_breakout(collector, caplog):
    c, g = collector(forbid_chain=True)
    c.gate.hit("option chain", Exception("Access Forbidden"))   # what chain_loop does on the first refusal
    spot = float(g.series["NIFTY"]["close"].iloc[-1])
    with caplog.at_level("WARNING"):
        _ticks(c, at_open(), _orb_path(spot))
    assert any("BREAKOUT: NIFTY broke above" in m for m in caplog.messages)
    assert c.store.query("SELECT * FROM signals").empty


def test_restart_mid_session_keeps_the_opening_range(collector, monkeypatch):
    """After a restart (settings change, daily fresh start) the 5-minute candles since 09:15 come back from the
    1-minute candles already stored, so the opening-range breakout still fires."""
    from algotrade import live
    c, g = collector()
    spot = float(g.series["NIFTY"]["close"].iloc[-1])
    path = _orb_path(spot)
    _ticks(c, at_open(), path[:31])                             # 09:15 .. 09:45, then the collector restarts
    monkeypatch.setattr(live, "now_ist", lambda: at_open(31))
    c2 = live.Collector(config.load_config())
    c2.start_feed()
    _ticks(c2, at_open(31), path[31:])
    assert [x.start.strftime("%H:%M") for x in c2.builders5["NIFTY"].done][:3] == ["09:15", "09:20", "09:25"]
    sig = c2.store.query("SELECT * FROM signals")
    orb = sig[sig["kind"] == "ORB"]
    assert len(orb) == 1 and orb["action"].iloc[0] == "BUY CE"
    moves = sig[sig["kind"] == "MOVE"]
    assert not moves.duplicated(["action", "level"]).any(), "a fast move must not fire again after a restart"


def test_collector_polls_prices_when_feed_is_down(collector, caplog):
    with caplog.at_level("WARNING"):
        c, g = collector(feed_fails=True)
    FakeFeed.fail = False
    assert not c.feed_started and any("polling" in m for m in caplog.messages)
    n = c.poll_prices_once()
    assert n == len(c.universe)                                   # every index and F&O stock got a price
    assert {"NIFTY", "SENSEX", "RELIANCE"} <= set(c.last_tick)
    assert c.poll_prices_once() == 0                              # fresh prices are not polled again


def test_one_bad_symbol_does_not_stop_price_polling(collector, caplog):
    c, g = collector(bad_ltp={"NSE_TCS"})
    with caplog.at_level("WARNING"):
        n = c.poll_prices_once()
    assert n == len(c.universe) - 1 and "NSE_TCS" in c.bad_ltp
    calls = g.calls["ltp"]
    c.last_tick.clear()
    assert c.poll_prices_once() == len(c.universe) - 1 and g.calls["ltp"] == calls + 1   # TCS left out now


def test_collector_builds_plan_after_close(collector, monkeypatch):
    from algotrade import live, timeutil
    c, g = collector()
    after = datetime.combine(trading_day(), datetime.min.time(), IST) + timedelta(hours=15, minutes=40)
    monkeypatch.setattr(live, "now_ist", lambda: after)
    monkeypatch.setattr(timeutil, "now_ist", lambda: after)
    c.maybe_build_plan()
    pd_, built, fno, shares, _ = c.store.latest_plan()
    assert pd_ and not fno.empty and not shares.empty and not c.building
    calls = g.calls["hist"]
    c.maybe_build_plan()                                          # already built: no second build
    assert g.calls["hist"] == calls
    during = after.replace(hour=11)
    monkeypatch.setattr(live, "now_ist", lambda: during)
    c.store.conn.execute("DELETE FROM plan_meta")
    c.maybe_build_plan()                                          # never during market hours
    assert g.calls["hist"] == calls


def test_daily_fresh_start(collector, monkeypatch):
    """Groww tokens expire at 06:00: the collector re-executes itself at 06:05 (fresh login, instruments, expiries).
    A plan build still running then gets 30 minutes to finish, never more: on a Mac that slept, one crawled on for
    days and kept the price feed on an expired login."""
    from algotrade import live
    c, g = collector()
    assert c.restart_at.time().strftime("%H:%M") == "06:05" and c.restart_at > c.started
    calls = []
    c._exec = lambda exe, args: calls.append(args)
    monkeypatch.setattr(live, "now_ist", lambda: c.restart_at + timedelta(minutes=1))
    c.building = True
    assert not c.maybe_restart() and not calls                       # waits for the plan build to finish ...
    monkeypatch.setattr(live, "now_ist", lambda: c.restart_at + live.RESTART_WAIT)
    assert c.maybe_restart() and len(calls) == 1                     # ... for 30 minutes at most
    c.building = False
    monkeypatch.setattr(live, "now_ist", lambda: c.restart_at + timedelta(minutes=1))
    assert c.maybe_restart() and calls[1][-2:] == ["-m", "algotrade.live"] and c.stop.is_set()


def test_fresh_start_when_live_prices_stop(collector, monkeypatch, caplog):
    """No live price at all for 10 minutes of market hours (an expired feed login, a Mac that slept and woke up):
    warn, give the feed 2 more minutes to come back by itself, then start afresh with a new Groww login. Counted
    from the open, so the quiet night before doesn't count, and a price that comes back starts the count again."""
    from algotrade import live
    c, _g = collector()
    calls = []
    c._exec = lambda exe, args: calls.append(args)
    t0 = at_open(60)                                                 # 10:15
    clock = {"t": t0}
    monkeypatch.setattr(live, "now_ist", lambda: clock["t"])
    c.started, c.restart_at = t0 - timedelta(hours=3), t0 + timedelta(hours=20)

    def at(minutes):
        clock["t"] = t0 + timedelta(minutes=minutes)
        return clock["t"]

    c.last_tick = {"NIFTY": (t0 - timedelta(minutes=5)).timestamp()}
    assert c.prices_stopped(at(0)) == 0                              # 5 quiet minutes: nothing to do
    with caplog.at_level("WARNING"):
        assert c.prices_stopped(at(6)) == 0                          # 11 minutes: noticed and said ...
    assert "No live prices for 11 minutes" in caplog.text
    assert c.prices_stopped(at(7)) == 0 and not c.maybe_restart()    # ... the feed gets 2 more minutes
    c.last_tick["NIFTY"] = at(7.5).timestamp()                       # a price came back: the count starts again
    assert c.prices_stopped(at(8)) == 0 and c.quiet_since is None
    assert c.prices_stopped(at(18)) == 0 and c.quiet_since is not None
    assert c.prices_stopped(at(19.9)) == 0
    at(20.5)
    with caplog.at_level("INFO"):
        assert c.maybe_restart() and calls[0][-2:] == ["-m", "algotrade.live"]
    assert "no live prices for 13 minutes of market hours" in caplog.text
    c.quiet_since, c.last_tick = None, {}
    morning = at_open(1)                                             # 9:16, nothing since yesterday: too early
    assert c.prices_stopped(morning) == 0 and c.quiet_since is None
    evening = at_open(400)                                           # 15:55: market closed, never
    assert c.prices_stopped(evening) == 0


def test_collector_polls_chain(collector, monkeypatch):
    from algotrade import live
    c, g = collector()
    monkeypatch.setattr(live, "now_ist", lambda: at_open(100))       # 10:55, well before the close
    r = c.universe[c.universe["underlying"] == "SENSEX"].iloc[0]
    c.poll_chain("SENSEX", r["nearest_expiry"])
    c.poll_chain("SENSEX", r["nearest_expiry"])
    cs = c.store.query("SELECT * FROM chain_summary")
    assert list(cs["underlying"]) == ["SENSEX", "SENSEX"] and cs["pcr"].notna().all()
    snaps = c.store.query("SELECT COUNT(DISTINCT ts) AS n FROM chain_rows")["n"].iloc[0]
    assert snaps == 1                                              # full rows at most every 15 minutes


def test_expiry_day_cards_use_the_next_expiry(collector):
    c, g = collector()
    info = dict(c.info["NIFTY"])
    today = info["nearest_expiry"]
    info["next_expiry"] = today + timedelta(days=7)
    exp, note = c._expiry_for_cards(info, today)
    assert exp == info["next_expiry"] and "next expiry" in note
    assert c._expiry_for_cards(info, today - timedelta(days=1)) == (today, "")


def _stock_tick(c, sym, at, price):
    tok = str(1000 + list(STOCKS).index(sym) + 1)
    FakeFeed.last.push_ltp("NSE", tok, int(at.timestamp() * 1000), price)
    c.pump_feed_once()
    c.drain()


def test_fast_move_alert_fires_on_the_live_price(collector):
    """A stock running away from yesterday's close alerts at once (no candle wait), once per step, from 09:30."""
    c, g = collector()
    _stock_tick(c, "RELIANCE", at_open(1), 1300.0)              # first price: loads yesterday's close
    prev = c.detectors["RELIANCE"].prev_close
    assert prev and c.detectors["RELIANCE"].move_steps == (3.0, 5.0, 7.0)
    _stock_tick(c, "RELIANCE", at_open(5), prev * 1.04)         # 09:20: too early, nothing yet
    assert c.store.query("SELECT * FROM signals WHERE kind='MOVE'").empty
    _stock_tick(c, "RELIANCE", at_open(15) + timedelta(seconds=20), prev * 1.041)    # 09:30:20: fires the 3% step
    _stock_tick(c, "RELIANCE", at_open(16), prev * 1.045)       # same step: nothing new
    _stock_tick(c, "RELIANCE", at_open(17) + timedelta(seconds=7), prev * 1.052)       # 5% step, mid-candle
    sig = c.store.query("SELECT * FROM signals WHERE kind='MOVE' ORDER BY time")
    assert list(sig["action"]) == ["BUY CE", "BUY CE"]
    assert [round(x / prev, 3) for x in sig["level"]] == [1.03, 1.05]
    assert sig["time"].iloc[1].startswith(at_open(17).strftime("%Y-%m-%dT%H:%M"))   # at the tick, not a candle close
    assert "Fast move: RELIANCE is up 5.2% today" in sig["reason"].iloc[1]
    assert (sig["stop_loss"] < sig["entry"]).all() and (sig["entry"] < sig["target"]).all()
    _stock_tick(c, "RELIANCE", at_open(20), prev * 0.965)       # a fall is its own direction: 3% down -> BUY PE
    down = c.store.query("SELECT * FROM signals WHERE kind='MOVE' AND action='BUY PE'")
    assert len(down) == 1 and down["trading_symbol"].iloc[0].endswith("PE")


def test_fast_move_not_repeated_after_restart(collector, monkeypatch):
    from algotrade import live
    c, g = collector()
    _stock_tick(c, "SBIN", at_open(1), 800.0)
    prev = c.detectors["SBIN"].prev_close
    _stock_tick(c, "SBIN", at_open(16), prev * 1.035)
    assert len(c.store.query("SELECT * FROM signals WHERE kind='MOVE'")) == 1
    monkeypatch.setattr(live, "now_ist", lambda: at_open(20))
    c2 = live.Collector(config.load_config())
    c2.start_feed()
    _stock_tick(c2, "SBIN", at_open(20), prev * 1.036)          # still past 3%: already alerted before the restart
    _stock_tick(c2, "SBIN", at_open(21), prev * 1.037)
    assert len(c2.store.query("SELECT * FROM signals WHERE kind='MOVE'")) == 1
    _stock_tick(c2, "SBIN", at_open(22), prev * 1.055)          # the next step still fires
    assert len(c2.store.query("SELECT * FROM signals WHERE kind='MOVE'")) == 2


def test_live_prices_change_from_yesterdays_close(collector, monkeypatch):
    from algotrade import live
    c, g = collector()
    monkeypatch.setattr(live, "now_ist", lambda: at_open(30))
    _stock_tick(c, "TCS", at_open(1), 3000.0)
    prev = c.detectors["TCS"].prev_close
    _stock_tick(c, "TCS", at_open(2), prev * 1.081)
    rows = {r["symbol"]: r for r in c.live_prices()["rows"]}
    assert rows["TCS"]["change_pct"] == 8.1 and rows["TCS"]["prev_close"] == prev
    assert rows["TCS"]["high"] == max(3000.0, prev * 1.081) and rows["TCS"]["low"] == min(3000.0, prev * 1.081)
    assert rows["TCS"]["open"] == 3000.0 and rows["TCS"]["is_index"] is False
    # the file the dashboard reads
    path = config.ROOT / "data" / "live_prices.json"
    monkeypatch.setattr(c.stop, "wait", lambda t=None: c.stop.set() or True)
    c.prices_loop()
    d = json.loads(path.read_text())
    assert d["session"] == at_open().date().isoformat() and any(r["symbol"] == "TCS" for r in d["rows"])


def test_breakout_without_option_prices_is_logged(collector, caplog, monkeypatch):
    c, g = collector()
    from algotrade import breakout
    monkeypatch.setattr(breakout, "pick_strike", lambda *a, **k: None)
    _stock_tick(c, "INFY", at_open(1), 1500.0)
    prev = c.detectors["INFY"].prev_close
    with caplog.at_level("WARNING"):
        _stock_tick(c, "INFY", at_open(16), prev * 1.04)
    assert any("BREAKOUT: INFY is up 4.0% today" in m and "no CE prices" in m for m in caplog.messages)
