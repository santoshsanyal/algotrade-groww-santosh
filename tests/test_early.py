"""Early mover score: the scoring itself, the backtest on past days, and the live scanner inside the collector."""
import json
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from mockgroww import FakeFeed, MockGroww  # noqa: E402
from test_e2e import home, trading_day  # noqa: E402,F401  (fixture)

import algotrade.config as config  # noqa: E402
from algotrade import early  # noqa: E402
from algotrade.ratelimit import RateLimiter  # noqa: E402
from algotrade.storage import Store  # noqa: E402
from algotrade.timeutil import IST, prev_trading_day  # noqa: E402

FAST = RateLimiter(10**6, 10**7)


def _ctx(curve_total=75_000.0, **kw):
    c = early.Context(prev_close=100.0, prev_high=101.0, prev_low=99.0, high20=102.0, low20=97.0, squeeze=False)
    c.vol_curve, c.vol_basis = curve_total * early.DEFAULT_PROFILE, "profile"
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def _bars(path, vol):
    c = np.asarray(path, float)
    o = np.r_[path[0], c[:-1]]
    return o, np.maximum(o, c) * 1.001, np.minimum(o, c) * 0.999, c, np.full(len(c), float(vol))


def test_strong_up_morning_scores_high_and_is_flagged():
    ctx = _ctx()
    path = np.linspace(101.5, 103.4, 6)          # gap up 1.5%, then climbs to +3.4% by 9:45 (6 candles)
    o, h, l, c, v = _bars(path, 75_000 * early.DEFAULT_PROFILE[5] / 6 * 3)   # 3x the usual volume
    r = early.score(ctx, o, h, l, c, v, nifty_chg=0.2, oi_chg=6.0, sector_chg=1.6, n_peers=4, sector="IT")
    assert r["dir"] == "UP" and r["chg"] == pytest.approx(3.4) and r["rvol"] == pytest.approx(3.0, rel=0.01)
    assert r["score"] >= 85 and early.is_flag(r)
    assert set(r["parts"]) == {"volume", "vs_nifty", "vwap", "breakout", "gap", "oi", "sector", "squeeze"}
    assert abs(sum(r["parts"].values()) - r["score"]) <= 1
    text = " ".join(r["why"])
    assert "volume 3.0×" in text and "above the opening range" in text and "20-day high" in text
    assert "long buildup" in text and "IT peers +1.6%" in text and "gapped up 1.5% and held" in text
    assert r["vwap_side"] == "holding"


def test_lost_vwap_is_marked_but_only_from_940():
    """Up on the day but back below VWAP: still direction UP, marked "lost" (a reason not to chase it). In the
    first few candles VWAP means little, so nothing is marked before the 9:35-9:40 candle."""
    ctx = _ctx()
    path = [101.0, 103.0, 104.0, 103.5, 102.0, 101.2]          # ran up, then fell back under the day's average
    o, h, l, c, v = _bars(path, 20_000)
    r = early.score(ctx, o, h, l, c, v)
    assert r["dir"] == "UP" and r["chg"] == pytest.approx(1.2) and r["vwap_side"] == "lost"
    assert r["parts"]["vwap"] == 0
    r3 = early.score(ctx, *(x[:3] for x in (o, h, l, c, v)))
    assert r3["vwap_side"] is None
    late = early.score(ctx, o[2:], h[2:], l[2:], c[2:], v[2:], idx=np.arange(2, 6))
    assert late["vwap_side"] is not None


def test_daily_candles_without_an_open_still_give_the_context(home):  # noqa: F811
    """Groww's daily candles often come without an open price. The score only needs highs, lows and closes, so
    those days must not be thrown away (they were: the 20-day levels and the squeeze had 1-2 days to work with)."""
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    days = pd.date_range("2026-06-01", periods=60, freq="B")
    c = np.linspace(100, 130, 60)
    df = pd.DataFrame({"time": days, "open": np.nan, "high": c + 1, "low": c - 1, "close": c, "volume": 1e6})
    df.loc[df.index[-1], "open"] = c[-2]
    store.save_daily("NOOPEN", df)
    d = store.load_daily("NOOPEN")                                  # kept, with the missing opens estimated
    assert len(d) == 60 and d["open_est"].sum() == 59 and (d["high"] >= d["close"]).all()
    assert len(store.load_daily("NOOPEN", need_open=True)) == 1     # the strict reading
    assert len(store.load_daily("NOOPEN", need_open=False)) == 60
    ctx = early.day_context(d)
    assert ctx.high20 == pytest.approx(c[-1] + 1) and ctx.low20 == pytest.approx(c[-20] - 1) and ctx.squeeze is not None
    from algotrade.candles import historical_to_frame
    resp = {"candles": [[1780000000 + i * 86400, None, 11 + i, 9 + i, 10 + i, 5] for i in range(5)]}
    assert historical_to_frame(resp, need_open=True).empty and len(historical_to_frame(resp)) == 5
    assert len(historical_to_frame(resp, need_open=False)) == 5


def test_mirror_down_morning_scores_the_same_way_down():
    ctx = _ctx()
    path = np.linspace(98.5, 96.6, 6)
    o, h, l, c, v = _bars(path, 75_000 * early.DEFAULT_PROFILE[5] / 6 * 3)
    r = early.score(ctx, o, h, l, c, v, nifty_chg=-0.2, oi_chg=6.0, sector_chg=-1.6, n_peers=4)
    assert r["dir"] == "DOWN" and r["score"] >= 85 and early.is_flag(r)
    assert any("short buildup" in w for w in r["why"]) and any("below the opening range" in w for w in r["why"])


def test_quiet_stock_scores_low_and_late_mover_is_not_flagged():
    ctx = _ctx()
    o, h, l, c, v = _bars([100.0, 100.1, 99.95, 100.05, 100.0, 100.1], 75_000 * early.DEFAULT_PROFILE[5] / 6)
    r = early.score(ctx, o, h, l, c, v, nifty_chg=0.0)
    assert r["score"] < 30 and not early.is_flag(r)
    late = {"score": 95, "chg": 8.5}                        # already +8.5%: no longer "early"
    assert not early.is_flag(late) and early.is_flag({"score": 70, "chg": -1.0})


def test_missing_parts_are_left_out_not_counted_as_zero():
    ctx = _ctx()
    ctx.vol_curve, ctx.squeeze = None, None
    path = np.linspace(101.5, 103.4, 6)
    o, h, l, c, v = _bars(path, 0)
    r = early.score(ctx, o, h, l, c, v, nifty_chg=0.2)       # no volume, OI, peers or squeeze information
    assert set(r["parts"]) == {"vs_nifty", "vwap", "breakout", "gap"} and r["score"] >= 80


def test_sector_moves_exclude_the_stock_itself():
    m = early.sector_moves({"INFY": 3.0, "TCS": 1.0, "WIPRO": 2.0, "RELIANCE": -1.0, "UNKNOWN1": 5.0})
    assert m["INFY"][0] == pytest.approx(1.5) and m["INFY"][1] == 2 and m["INFY"][2] == "IT"
    assert m["RELIANCE"][1] == 0 and m["UNKNOWN1"] == (None, 0, None)
    assert "SWIGGY" in early.peers_of("ETERNAL") and "ETERNAL" not in early.peers_of("ETERNAL")


def test_oi_change_adds_near_and_next_month():
    d0 = pd.Timestamp("2026-12-09 15:25", tz=IST)
    d1 = pd.Timestamp("2026-12-10 09:15", tz=IST)
    near = pd.DataFrame({"time": [d0, d1, d1 + pd.Timedelta(minutes=5)], "oi": [1000, 900, 950]})   # rolling over
    nxt = pd.DataFrame({"time": [d0, d1, d1 + pd.Timedelta(minutes=5)], "oi": [100, 300, 350]})
    at = pd.Timestamp("2026-12-10 09:25", tz=IST)
    assert early.oi_change([near, nxt], d0.date(), at) == pytest.approx((1300 / 1100 - 1) * 100, abs=0.01)
    early_at = pd.Timestamp("2026-12-10 09:20", tz=IST)      # the 9:20 candle hasn't closed yet at 9:20
    assert early.oi_change([near, nxt], d0.date(), early_at) == pytest.approx((1200 / 1100 - 1) * 100, abs=0.01)
    assert early.oi_change([pd.DataFrame()], d0.date(), at) is None


def test_context_squeeze_and_volume_pace():
    days = pd.date_range("2026-06-01", periods=150, freq="B", tz=IST)
    rng = np.random.default_rng(1)
    c = 100 + np.cumsum(rng.normal(0, 1, 150))
    c[-25:] = c[-26] + rng.normal(0, 0.05, 25)                 # four quiet weeks: a squeeze
    d = pd.DataFrame({"time": days, "open": c, "high": c + 0.3, "low": c - 0.3, "close": c, "volume": 1e6})
    d.loc[d.index[-1], ["high", "low"]] = [c[-1] + 0.05, c[-1] - 0.05]      # NR7 yesterday
    ctx = early.day_context(d)
    assert ctx.squeeze and "NR7" in ctx.squeeze_why and "Bollinger" in ctx.squeeze_why
    assert ctx.prev_close == pytest.approx(c[-1]) and ctx.vol_basis == "profile"
    assert ctx.vol_curve[-1] == pytest.approx(1e6)


def test_backtest_on_fake_groww(home, monkeypatch):  # noqa: F811
    from algotrade import backtest_early as be

    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    g = MockGroww(intraday=True)
    out = be.run(g, store, cfg, FAST, days=12, stocks=4)
    rows, s, meta = out["rows"], out["summary"], out["meta"]
    assert meta["days"] == 12 and meta["stocks"] == 4 and meta["with_oi"] == 4 and not meta["skipped"]
    assert set(rows["checkpoint"]) == set(be.CHECKPOINTS) and rows["date"].nunique() == 12
    assert "09:20" in be.CHECKPOINTS and rows["vwap_dist"].notna().all()
    assert rows["score"].between(0, 100).all() and rows["dir"].isin(["UP", "DOWN"]).all()
    assert rows["p_oi"].notna().any() and rows["p_volume"].notna().all()
    # a row's outcome is measured only from candles after its checkpoint
    r = rows.iloc[0]
    assert {"ret_exit", "mfe", "mae", "day_chg", "big"} <= set(rows.columns) and r["mfe"] >= r["ret_exit"] - 1e-9
    assert s["all"]["n"] == len(rows[rows["checkpoint"] == "09:45"]) and len(s["bands"]) == 6
    assert s["top3_move"]["n"] == s["top3"]["n"]
    lst = rows[(rows["score"] >= 40) & rows["chg"].abs().between(1, 6)]
    assert sum(v["holding"]["n"] + v["lost"]["n"] for v in s["vwap_side"]) == len(lst)
    assert {v["when"] for v in s["vwap_side"]} <= {"9:20 to 9:30", "9:45", "10:00 to 11:00"}
    assert be.read_status(config.ROOT)["state"] == "done"
    saved = store.plan_table("early_test_meta")
    assert json.loads(saved["json"].iloc[0])["summary"]["rows"] == s["rows"]
    calls = g.calls["hist"]
    again = be.run(g, store, cfg, FAST, days=12, stocks=4, reuse=True)    # same candles, no downloads
    assert g.calls["hist"] == calls and len(again["rows"]) == len(rows)
    third = be.run(g, store, cfg, FAST, days=12, stocks=4)       # same days and stocks: reused without asking
    assert g.calls["hist"] == calls and len(third["rows"]) == len(rows)
    be.run(g, store, cfg, FAST, days=11, stocks=4)               # other days: downloads again
    assert g.calls["hist"] > calls


def test_backtest_flags_a_planted_mover(home):  # noqa: F811
    """A stock in play (gap, trend, 3x volume) on the last test day must be flagged that day, early, in the
    right direction, and counted as a big mover that was caught."""
    from algotrade import backtest_early as be

    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    last = prev_trading_day(trading_day())
    g = MockGroww(intraday=True, today=datetime.combine(last, datetime.min.time(), IST) + timedelta(hours=16),
                  trend_today={"BEL": 0.06})
    out = be.run(g, store, cfg, FAST, days=10, symbols=["BEL", "SBIN", "TCS", "ITC"],
                 now=datetime.combine(last, datetime.min.time(), IST) + timedelta(hours=16))
    rows = out["rows"]
    bel = rows[(rows["symbol"] == "BEL") & (rows["date"] == last.isoformat())]
    assert bel["flag"].any() and (bel[bel["flag"]]["dir"] == "UP").all()
    assert bel[bel["flag"]]["checkpoint"].min() <= "10:00" and bel["day_chg"].iloc[0] == pytest.approx(6.0, abs=0.01)
    bm = out["summary"]["big_movers"]
    assert any(b["symbol"] == "BEL" and b["flagged_at"] for b in bm["list"])


# ---- live scanner --------------------------------------------------------------------------------
class NoThread:
    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        pass


@pytest.fixture
def scanner_at(home, monkeypatch):  # noqa: F811
    import threading

    from algotrade import live

    def make(minute, **kw):
        now = datetime.combine(trading_day(), datetime.min.time(), IST) + timedelta(hours=9, minutes=15 + minute)
        g = MockGroww(intraday=True, today=now, **kw)
        monkeypatch.setattr(live, "get_client", lambda: g)
        monkeypatch.setattr(live, "now_ist", lambda: now)
        monkeypatch.setattr(live, "threading", types.SimpleNamespace(Thread=NoThread, Event=threading.Event,
                                                                     RLock=threading.RLock))
        monkeypatch.setitem(sys.modules, "growwapi", types.SimpleNamespace(GrowwFeed=FakeFeed))
        c = live.Collector(config.load_config())
        c.early.limiter = FAST
        for sym in c.universe["underlying"]:          # what the feed + backfill give the collector
            c._backfill(sym)
            done = [p for p in (g._day_path(sym, now.date()) or []) if p[0] + pd.Timedelta(minutes=5) <= now]
            if done:
                c.last_price[sym] = float(done[-1][4])
                c.last_tick[sym] = 0
        return c, g, now
    return make


def test_live_scanner_flags_the_stock_in_play(scanner_at, caplog):
    c, g, now = scanner_at(50, trend_today={"BEL": 0.06})          # 10:05
    with caplog.at_level("WARNING"):
        n = c.early.scan_once(now)
    moving = [s for s in c.early.stocks() if abs(c.last_price[s] / c.detectors[s].prev_close - 1) * 100 >= 0.6]
    assert n == len(moving) and "BEL" in c.early.results
    bel = c.early.results["BEL"]
    assert bel["dir"] == "UP" and early.is_flag(bel) and bel["rvol"] > 2 and bel.get("oi_chg") is not None
    assert "BEL" in c.early.flagged and any("EARLY MOVER: BEL up" in m for m in caplog.messages)
    lp = c.live_prices()
    row = next(r for r in lp["rows"] if r["symbol"] == "BEL")
    assert row["early"]["flag"] and row["early"]["score"] == bel["score"] and row["early"]["why"]
    assert lp["early"]["flagged"][0]["symbol"] == "BEL" and lp["early"]["scanned"] == n
    caplog.clear()
    with caplog.at_level("WARNING"):
        c.early.scan_once(now + timedelta(minutes=5))
    assert not any("EARLY MOVER: BEL" in m for m in caplog.messages)       # announced once a day


def test_live_scanner_schedule_and_warm_up(scanner_at):
    c, g, now = scanner_at(-20)                                    # 8:55, before the open
    calls = g.calls["hist"]
    assert c.early.tick(now) is False and c.early.warmed
    assert len(c.early.ctx) == len(c.early.stocks()) and g.calls["hist"] - calls == len(c.early.stocks())
    open_ = now.replace(hour=9, minute=25, second=10)
    assert c.early.tick(open_) is False                           # wait for Groww to have the 9:20 candle
    assert c.early.tick(open_.replace(second=30)) is False        # no live prices yet: wait, don't use up the round
    assert "waiting for live prices" in c.early.status and c.early.updated is None
    for sym in c.early.stocks():
        c.last_price[sym] = c.detectors[sym].prev_close * 1.01
    assert c.early.tick(open_.replace(second=35)) is True
    assert c.early.tick(open_.replace(minute=27)) is False        # once per 5-minute candle
    assert c.early.tick(now.replace(hour=15, minute=45)) is False  # after the close


def test_live_scanner_first_scan_after_a_midday_start(scanner_at, monkeypatch):
    """Started after the open: nothing warmed up. The first scan gets each stock's history and today's candles in
    one request (not two), shows scores while it runs, and reports its progress instead of a stale status."""
    from algotrade import early_live

    c, g, now = scanner_at(280, trend_today={"BEL": 0.06})        # 13:55
    assert not c.early.ctx and c.early.status == "starting"
    monkeypatch.setattr(early_live, "PUBLISH_EVERY", 3)
    cash, seen = [], []
    real_candles, real_load = c.early._candles, c.early._load

    def spy_candles(sym, gsym, segment, *a, **k):
        if segment == "CASH":
            cash.append(sym)
        return real_candles(sym, gsym, segment, *a, **k)

    def spy_load(sym, t):
        seen.append((len(c.early.results), c.early.updated, c.early.status))
        return real_load(sym, t)
    monkeypatch.setattr(c.early, "_candles", spy_candles)
    monkeypatch.setattr(c.early, "_load", spy_load)
    n = c.early.scan_once(now)
    stocks = [s for s in cash if s != "NIFTY"]
    assert n >= 4 and len(stocks) == len(set(stocks)) == len(seen)          # one request per stock
    assert any(r > 0 and u is None for r, u, _ in seen)                      # scores shown before the end
    assert seen[0][2].startswith("first scan since the collector started: 0 of")
    assert c.early.updated == now.isoformat() and "BEL" in c.early.flagged
    cash.clear()
    c.early.scan_once(now + timedelta(minutes=5))                            # next round: today's candles only
    assert len([s for s in cash if s != "NIFTY"]) == len(stocks)


def test_live_scanner_pauses_without_historical_access(scanner_at):
    c, g, now = scanner_at(50)
    c.gate.hit("historical", Exception("Access Forbidden"))
    assert c.early.scan_once(now) == 0 and "paused" in c.early.status
