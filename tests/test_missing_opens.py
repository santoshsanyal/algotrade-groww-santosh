"""Groww's get_historical_candles leaves the open blank on every past daily candle (seen on a real account, Dec 2026:
73% of cached candles had no open). Dropping those candles left 1-2 days per stock, so the plan had 4 F&O
underlyings and skipped 2,323 stocks for "only 2 days of price history". These tests use GrowwLike, a mock with
those quirks, plus Groww's older endpoint, which still sends real opens."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from mockgroww import INDICES, SERIES, STOCKS, GrowwLike  # noqa: E402
from test_e2e import FAST, FNO_STOCKS, NSE_INDICES, build, home, status, trading_day  # noqa: E402,F401

import algotrade.config as config  # noqa: E402
from algotrade import prep  # noqa: E402
from algotrade.analysis import candle_patterns  # noqa: E402
from algotrade.candles import clean_ohlc, historical_to_frame  # noqa: E402
from algotrade.ratelimit import RateLimiter  # noqa: E402
from algotrade.storage import Store  # noqa: E402
from algotrade.timeutil import IST  # noqa: E402

MAINBOARD = {s for s in STOCKS if s not in {"NIFTYBEES", "GOLDBEES", "BANKBETA"}
             and SERIES.get(s, "EQ") in ("EQ", "BE", "BZ")} - {"BRANDNEW", "SUSPENDED"}


def frame(rows):
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"]).assign(
        time=lambda d: pd.to_datetime(d["time"]).dt.tz_localize(IST))


# ---- unit ------------------------------------------------------------------------------------------------------
def test_clean_ohlc_keeps_candles_without_an_open():
    df = frame([("2026-12-01", None, 105, 98, 104, 10), ("2026-12-02", None, 110, 106, 109, 10),   # gap up
                ("2026-12-03", 0, 112, 100, 101, 10), ("2026-12-04", 101.5, 103, 99, 100, 10),
                ("2026-12-05", 0, 0, 0, 0, 0), ("2026-12-08", None, None, 95, 97, 10)])        # unusable
    out = clean_ohlc(df)
    assert list(out["time"].dt.day) == [1, 2, 3, 4]                     # only the 0-price / no-high rows go
    assert list(out["open_est"]) == [True, True, True, False]
    assert out["open"].tolist() == [104, 106, 109, 101.5]               # previous close, kept in the day's range
    assert (out["low"] <= out["open"]).all() and (out["open"] <= out["high"]).all()
    again = clean_ohlc(out)                                             # a second pass keeps the flags
    assert list(again["open_est"]) == [True, True, True, False] and again["open"].tolist() == out["open"].tolist()


def test_historical_frame_from_groww_shape():
    resp = {"candles": [["2026-12-09T00:00:00", None, 1326.0, 1298.2, 1324.9, 22579195, None],
                        ["2026-12-10T00:00:00", None, 1322.0, 1275.0, 1278.8, 20770090, None],
                        ["2026-12-11T00:00:00", 1274.0, 1290.0, 1269.1, 1284.6, 9811056, None]]}
    df = historical_to_frame(resp)
    assert len(df) == 3 and list(df["open_est"]) == [True, True, False]
    assert df["open"].tolist() == [1324.9, 1322.0, 1274.0]   # 12-09's close 1324.9 is above 12-10's high: the high


def test_store_keeps_real_opens_and_never_blanks_them(tmp_path):
    s = Store(tmp_path / "m.db")
    est = clean_ohlc(frame([("2026-12-08", None, 1341.4, 1321.0, 1327.1, 1), ("2026-12-09", None, 1326, 1298.2, 1324.9, 1)]))
    s.save_daily("RELIANCE", est)
    raw = s.query("SELECT open FROM daily_candles ORDER BY date")
    assert raw["open"].isna().all()                                      # an estimate is not stored as a real open
    real = clean_ohlc(frame([("2026-12-08", 1329.9, 1341.5, 1321.0, 1327.1, 2)]))
    s.save_daily("RELIANCE", real)
    s.save_daily("RELIANCE", est)                                         # a later fetch without the open
    raw = s.query("SELECT date, open, volume FROM daily_candles ORDER BY date")
    assert raw["open"].iloc[0] == 1329.9 and pd.isna(raw["open"].iloc[1]) and raw["volume"].iloc[0] == 1
    d = s.load_daily("RELIANCE")
    assert len(d) == 2 and list(d["open_est"]) == [False, True] and d["open"].iloc[1] == 1326


def test_candle_patterns_ignore_estimated_opens():
    rows = [(f"2026-11-{i + 10:02d}", 100, 101, 99, 100, 1) for i in range(8)]
    rows[-2] = ("2026-11-16", 104, 104.5, 99.5, 100, 1)                 # red day
    rows[-1] = ("2026-11-17", 99, 106, 98.5, 105.5, 1)                  # engulfs it
    df = clean_ohlc(frame(rows))
    assert "bullish engulfing" in candle_patterns(df)
    df.loc[df.index[-1], "open_est"] = True
    assert "bullish engulfing" not in candle_patterns(df)


# ---- plan build ------------------------------------------------------------------------------------------------
def test_plan_has_every_fno_stock_when_opens_are_blank(home):
    """Only the newer endpoint works (older one removed): every candle is kept, opens are estimated."""
    _, store, g = build(home, GrowwLike(legacy="removed"))
    assert status(home)["state"] == "done"
    _, _, fno, shares, _ = store.latest_plan()
    assert set(fno["underlying"]) == FNO_STOCKS | NSE_INDICES
    assert set(shares["symbol"]) == MAINBOARD
    assert fno["futures_buildup"].notna().all()                          # futures candles have no open either
    d = store.load_daily("RELIANCE")
    assert len(d) > 200 and d["open_est"].mean() > 0.95
    sk = store.plan_table("plan_skips")
    assert not sk["reason"].str.contains("price history").any() or set(sk.loc[sk["reason"].str.contains(
        "price history"), "symbol"]) == {"BRANDNEW"}
    trades = store.plan_table("plan_trades")
    assert len(trades) > 0 and trades["r"].min() > -4 and abs(trades["r"].mean()) < 1.5
    assert g.calls["legacy"] < prep.LEGACY_MAX_FAILS + 1                 # gave up on the removed endpoint quickly


def test_plan_gets_real_opens_from_the_older_endpoint(home):
    _, store, g = build(home, GrowwLike())
    _, _, fno, shares, _ = store.latest_plan()
    assert set(fno["underlying"]) == FNO_STOCKS | NSE_INDICES and set(shares["symbol"]) == MAINBOARD
    raw = store.query("SELECT date, open FROM daily_candles WHERE symbol='RELIANCE' ORDER BY date")
    assert len(raw) > 200 and raw["open"].notna().all()
    want = g.series["RELIANCE"].assign(date=lambda x: x["time"].dt.strftime("%Y-%m-%d")).set_index("date")["open"]
    assert np.allclose(raw.set_index("date")["open"], want.loc[raw["date"]])
    assert store.query("SELECT COUNT(*) n FROM daily_candles WHERE open IS NULL")["n"][0] == 0
    assert g.calls["legacy"] == store.query("SELECT COUNT(*) n FROM daily_version")["n"][0]   # 1 call each, even a year


def test_indices_fall_back_when_the_older_endpoint_does_not_know_them(home):
    _, store, g = build(home, GrowwLike(legacy="no_index"))
    _, _, fno, _, _ = store.latest_plan()
    assert set(fno["underlying"]) == FNO_STOCKS | NSE_INDICES
    assert store.query("SELECT COUNT(*) n FROM daily_candles WHERE symbol='RELIANCE' AND open IS NULL")["n"][0] == 0
    assert len(store.load_daily("NIFTY")) > 200


def test_upgrade_from_a_cache_with_blank_opens(home):
    """The real account's database: F&O histories saved with blank opens, newer stocks saved with only the 1-2 days
    that had an open, all marked as downloaded after the close. The first build after the fix re-downloads every
    history once (with real opens); the next one is incremental again."""
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    g = GrowwLike()
    now = datetime.now(IST)
    fetched = now.isoformat()
    for sym, df in g.series.items():
        if sym.startswith("MCX:"):
            continue
        d = df[df["time"] >= now - timedelta(days=350)] if sym in FNO_STOCKS or sym in INDICES or sym == "INDIAVIX" \
            else df.tail(2)
        rows = [(sym, t.strftime("%Y-%m-%d"), None if i < len(d) - 1 else o, h, l, c, v)
                for i, (t, o, h, l, c, v) in enumerate(zip(d["time"], d["open"], d["high"], d["low"], d["close"],
                                                            d["volume"]))]
        store.conn.executemany("INSERT INTO daily_candles VALUES (?,?,?,?,?,?,?)", rows)
        store.conn.execute("INSERT INTO daily_fetch VALUES (?,?)", (sym, fetched))
    store.conn.commit()
    prep.run(g, store, cfg, RateLimiter(FAST["per_sec"], FAST["per_min"]))
    _, _, fno, shares, _ = store.latest_plan()
    assert set(fno["underlying"]) == FNO_STOCKS | NSE_INDICES and set(shares["symbol"]) == MAINBOARD
    assert store.query("SELECT COUNT(*) n FROM daily_candles WHERE symbol IN ('RELIANCE', 'SMALLCO') "
                       "AND open IS NULL")["n"][0] == 0
    assert min(en - st for _, st, en in g.legacy_windows) > timedelta(days=170)   # every history in full, once
    first = len(g.legacy_windows)
    prep.run(g, store, cfg, RateLimiter(FAST["per_sec"], FAST["per_min"]))
    later = [(sym, en - st) for sym, st, en in g.legacy_windows[first:]]
    young = {"NEWLIST", "BRANDNEW", "SUSPENDED"}                         # under 100 days: always fetched in full
    assert later and all(d < timedelta(days=10) for sym, d in later if sym not in young)   # then only recent days


def test_fetch_daily_starts_the_older_endpoint_at_midnight(home):
    cfg = config.load_config()
    store = Store(home / "data" / "market.db")
    g = GrowwLike()
    now = datetime.combine(trading_day(), datetime.min.time(), IST) + timedelta(hours=18)
    lim = RateLimiter(FAST["per_sec"], FAST["per_min"])
    st = prep.new_legacy_state()
    a = prep.fetch_daily(g, store, "RELIANCE", "NSE-RELIANCE", now, lim, False, "NSE", cfg, tsym="RELIANCE", legacy=st)
    first = (now - timedelta(days=179)).date()
    want = g.series["RELIANCE"][g.series["RELIANCE"]["time"].dt.date >= first]
    assert len(a) == len(want) and not a["open_est"].any() and st["used"] == 1 and g.calls["hist"] == 0


def test_need_open_drops_candles_without_a_real_open(tmp_path):
    df = frame([("2026-12-01", None, 105, 98, 104, 10), ("2026-12-02", 107, 110, 106, 109, 10)])
    assert len(clean_ohlc(df)) == 2 and len(clean_ohlc(df, need_open=True)) == 1
    assert len(clean_ohlc(clean_ohlc(df), need_open=True)) == 1           # an estimated open is not a real one
    s = Store(tmp_path / "m.db")
    s.save_daily("X", clean_ohlc(df))
    assert len(s.load_daily("X")) == 2 and len(s.load_daily("X", need_open=True)) == 1
