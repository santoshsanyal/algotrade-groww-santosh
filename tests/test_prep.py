import json
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from algotrade.analysis import analyse, candle_patterns, cluster, support_resistance
from algotrade.backtest_daily import backtest_symbol, simulate_next_day, summarise
from algotrade.config import load_config
from algotrade.prep import build_share_row, fno_context, plan_date_for, run, share_qty, share_universe, spread_idea
from algotrade.ratelimit import RateLimiter
from algotrade.storage import Store
from algotrade.timeutil import IST

CFG = load_config()


def series(n=260, drift=0.001, vol=0.012, seed=1, start=500.0):
    rng = np.random.default_rng(seed)
    c = start * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.008, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.008, n))
    return pd.DataFrame(dict(time=pd.date_range("2025-12-01", periods=n, freq="B", tz=IST),
                             open=o, high=h, low=l, close=c, volume=rng.integers(200000, 400000, n).astype(float)))


def test_plan_date():
    assert plan_date_for(datetime(2026, 12, 10, 16, 0, tzinfo=IST)).isoformat() == "2026-12-11"
    assert plan_date_for(datetime(2026, 12, 11, 16, 0, tzinfo=IST)).isoformat() == "2026-12-14"
    assert plan_date_for(datetime(2026, 12, 14, 8, 0, tzinfo=IST)).isoformat() == "2026-12-14"
    # NSE holidays are skipped: Christmas (Fri 25 Dec 2026) -> the plan after Thursday is for Monday
    assert plan_date_for(datetime(2026, 12, 24, 16, 0, tzinfo=IST)).isoformat() == "2026-12-28"
    assert plan_date_for(datetime(2026, 12, 25, 10, 0, tzinfo=IST)).isoformat() == "2026-12-28"
    # a holiday added in config.yaml (session.holidays) counts too
    cfg = {**CFG, "session": {**CFG["session"], "holidays": ["2026-12-11"]}}
    assert plan_date_for(datetime(2026, 12, 10, 16, 0, tzinfo=IST), cfg).isoformat() == "2026-12-14"


def test_trading_calendar_and_settled_close():
    from datetime import date

    from algotrade.timeutil import is_trading_day, last_settled_close, next_trading_day, prev_trading_day
    assert not is_trading_day(date(2026, 12, 25)) and not is_trading_day(date(2026, 12, 12))   # holiday, Saturday
    assert next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert prev_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)
    # 2027 from NSE's circular: New Year's Day trades; Holi and the Ambedkar Jayanti / Ram Navami pair don't
    assert is_trading_day(date(2027, 1, 1)) and not is_trading_day(date(2027, 3, 22))
    assert next_trading_day(date(2027, 4, 13)) == date(2027, 4, 16)
    days = [date(2027, 1, 1) + timedelta(days=k) for k in range(365)]
    assert sum(d.weekday() < 5 and not is_trading_day(d) for d in days) == 10    # NSE's 10 weekday holidays
    at = lambda *a: datetime(*a, tzinfo=IST)  # noqa: E731
    # the latest finished session: today only once it has closed
    assert last_settled_close(at(2026, 12, 10, 15, 36)).date() == date(2026, 12, 10)
    assert last_settled_close(at(2026, 12, 10, 11, 0)).date() == date(2026, 12, 9)
    assert last_settled_close(at(2026, 12, 12, 11, 0)).date() == date(2026, 12, 11)    # Saturday -> Friday
    assert last_settled_close(at(2026, 12, 28, 8, 0)).date() == date(2026, 12, 24)     # Monday after Christmas


def test_analyse_uptrend_vs_downtrend():
    up, dn = analyse(series(drift=0.004, seed=2)), analyse(series(drift=-0.004, seed=3))
    assert up["trend_daily"] == "UP" and up["score"] > 30 and up["setup"] in ("LONG", "BOTH")
    assert dn["trend_daily"] == "DOWN" and dn["score"] < -30 and dn["setup"] in ("SHORT", "BOTH")
    assert up["long_stop"] < up["long_entry"] < up["long_target"]
    assert dn["short_target"] < dn["short_entry"] < dn["short_stop"]
    assert up["reasons"] and analyse(series(n=30)) is None


def test_relative_strength_and_levels():
    bench = series(drift=0.0, seed=5)
    a = analyse(series(drift=0.004, seed=2), bench)
    assert a["rs20"] is not None
    assert cluster([100, 100.4, 105], 1) == [(100.2, 2), (105.0, 1)]
    sr = support_resistance(series(seed=7), 5)
    assert sr["support"] is None or sr["support"] < series(seed=7)["close"].iloc[-1]


def test_candle_patterns():
    df = series(n=10)
    df.loc[8, ["open", "close", "high", "low"]] = [105, 100, 106, 99]
    df.loc[9, ["open", "close", "high", "low"]] = [99, 107, 108, 98]
    assert "bullish engulfing" in candle_patterns(df)


def test_simulate_next_day():
    a = dict(long_entry=100, long_stop=95, long_target=110, short_entry=90, short_stop=95, short_target=80)
    assert simulate_next_day(a, pd.Series(dict(open=98, high=99, low=97, close=98)), "LONG") is None
    assert simulate_next_day(a, pd.Series(dict(open=98, high=112, low=97, close=111)), "LONG") == pytest.approx(1.98, abs=0.01)
    assert simulate_next_day(a, pd.Series(dict(open=98, high=112, low=94, close=111)), "LONG") < -1   # stop first
    assert simulate_next_day(a, pd.Series(dict(open=91, high=92, low=85, close=88)), "SHORT") > 0


def test_backtest_and_summary():
    tr = pd.DataFrame(backtest_symbol(series(drift=0.003, seed=4), None, days=40))
    s = summarise(tr)
    assert not s.empty and {"win_rate_%", "avg_R", "signals"} <= set(s.columns)


def test_share_sizing_from_risk_only():
    budget = CFG["capital"] * CFG["risk"]["risk_per_trade_pct"] / 100
    assert share_qty(505, 497, CFG) == int(budget // 8)          # no capital cap
    a = analyse(series(drift=0.004, seed=2))
    row = build_share_row("ABC", a, False, CFG)
    assert row["risk_rupees"] <= budget + 1 and row["qty"] >= 1


def test_fno_context_and_spread():
    cs = pd.DataFrame([dict(ts="t0", spot=100, pcr=0.9, atm=100, max_pain=100),
                       dict(ts="t1", spot=102, pcr=1.1, atm=100, max_pain=100)])
    rows = []
    for ts, pe_oi in (("t0", 100), ("t1", 300)):
        for k in (95, 100, 105, 110):
            rows.append(dict(ts=ts, strike=k, side="CE", oi=100, ltp=max(1, 102 - k + 5), iv=15))
            rows.append(dict(ts=ts, strike=k, side="PE", oi=pe_oi, ltp=max(1, k - 102 + 5), iv=16))
    cr = pd.DataFrame(rows)
    ctx = fno_context(cs, cr, pd.Series(np.linspace(10, 20, 30)))
    assert "bullish" in ctx["oi_view"] and ctx["pcr_change"] == pytest.approx(0.2) and ctx["iv_pct"] is not None
    sp = spread_idea(cr[cr.ts == "t1"], "CE", 102, 6, 50)
    assert sp and sp["max_loss"] > 0 and "Buy 100 CE" in sp["text"]


class FakeGroww:
    def __init__(self, fail=None):
        self.fail = fail
        self.data = {"NIFTY": series(seed=11, start=24000, drift=0.0005), "ABC": series(seed=2, drift=0.004),
                     "XYZ": series(seed=3, drift=-0.004, start=300), "PENNY": series(seed=9, start=5)}

    def get_all_instruments(self):
        rows = []
        for sym, tok in [("NIFTY", "26000"), ("ABC", "111")]:
            rows.append(dict(exchange="NSE", segment="FNO", instrument_type="CE", underlying_symbol=sym, strike_price="100",
                             lot_size="65", expiry_date="2099-12-31", underlying_exchange_token=tok, series=None,
                             exchange_token="9" + tok, groww_symbol=f"NSE-{sym}-X", trading_symbol=f"{sym}X"))
        for sym, tok in [("NIFTY", "26000"), ("ABC", "111"), ("XYZ", "222"), ("PENNY", "333")]:
            rows.append(dict(exchange="NSE", segment="CASH", instrument_type="EQ", underlying_symbol=None, strike_price=None,
                             lot_size="1", expiry_date=None, underlying_exchange_token=None, exchange_token=tok,
                             series="EQ" if sym != "NIFTY" else None, groww_symbol=f"NSE-{sym}", trading_symbol=sym))
        return pd.DataFrame(rows)

    def get_option_chain(self, exchange, underlying, expiry_date):
        spot = float(self.data[underlying]["close"].iloc[-1])
        step = 50 if spot > 5000 else 10
        atm = round(spot / step) * step
        strikes = {}
        for k in range(-3, 4):
            st_ = atm + k * step
            strikes[str(st_)] = {"CE": {"trading_symbol": f"{underlying}{st_}CE", "ltp": max(1, spot - st_ + step),
                                        "open_interest": 1000 + 100 * k, "volume": 5, "greeks": {"iv": 15}},
                                 "PE": {"trading_symbol": f"{underlying}{st_}PE", "ltp": max(1, st_ - spot + step),
                                        "open_interest": 1500 - 100 * k, "volume": 5, "greeks": {"iv": 16}}}
        return {"underlying_ltp": spot, "strikes": strikes}

    def get_ltp(self, segment, exchange_trading_symbols):
        return {s: float(self.data[s[4:]]["close"].iloc[-1]) for s in exchange_trading_symbols}

    def get_historical_candles(self, **kw):
        if self.fail:
            raise Exception(self.fail)
        d = self.data[kw["groww_symbol"].split("-")[1]]
        return {"candles": [[int(t.timestamp()), o, h, l, c, v] for t, o, h, l, c, v in d.itertuples(index=False)]}


def test_prep_run_end_to_end(monkeypatch, tmp_path):
    import algotrade.config as c
    monkeypatch.setattr(c, "ROOT", tmp_path)
    store = Store(tmp_path / "m.db")
    cfg = {**CFG, "shares": {**CFG["shares"], "min_turnover_cr": 0, "backtest_days": 20}}
    run(FakeGroww(), store, cfg, RateLimiter(10**6, 10**7))
    st = json.loads((tmp_path / "data" / "prep_status.json").read_text())
    assert st["state"] == "done", st
    d, b, fno, shares, track = store.latest_plan()
    assert set(fno["underlying"]) == {"NIFTY", "ABC"}
    assert fno["pcr"].notna().all() and fno["call_oi_wall"].notna().all()       # OI fetched after hours
    assert fno["oi_view"].str.contains("end-of-day").all()
    sh = shares.set_index("symbol")
    assert "PENNY" in sh.index and bool(sh.loc["PENNY", "penny"])   # every stock is rated; cheap ones are flagged
    assert not bool(sh.loc["ABC", "penny"])
    assert "NIFTY" not in set(shares.get("symbol", []))          # indices are not shares
    assert not track.empty
    sig = store.plan_table("plan_strategy_signals")             # the 23 classic strategies, F&O underlyings only
    assert set(sig["symbol"]) == {"NIFTY", "ABC"} and len(sig) == 46
    assert len(store.plan_table("plan_strategy_summary")) == 23
    assert store.plan_table("plan_strategy_meta").iloc[0]["symbols"] == 2
    # second run uses the cache and still works
    run(FakeGroww(), store, cfg, RateLimiter(10**6, 10**7))


def test_long_phases_keep_the_status_fresh(monkeypatch, tmp_path, caplog):
    """After the download, the build left its status unchanged until it ended. On 31 Dec 2026 its analysis ran for
    hours: the dashboard said the build had stopped, and the alert test, which pauses only for a build whose status
    is fresh, would have run beside it on the same Groww rate limit."""
    import logging

    import algotrade.config as c
    from algotrade import prep
    monkeypatch.setattr(c, "ROOT", tmp_path)
    monkeypatch.setattr(prep, "STATUS_EVERY_S", 0)
    monkeypatch.setattr(prep, "LOG_EVERY_S", 0)
    seen, real = [], prep._status
    monkeypatch.setattr(prep, "_status", lambda *a: (seen.append(a), real(*a)))
    cfg = {**CFG, "shares": {**CFG["shares"], "min_turnover_cr": 0, "backtest_days": 20}}
    with caplog.at_level(logging.INFO, logger=prep.log.name):
        run(FakeGroww(), Store(tmp_path / "m.db"), cfg, RateLimiter(10**6, 10**7))
    analysing = [a for a in seen if a[1].startswith("Analysing every symbol (")]
    n = len(analysing)
    assert n >= 3 and analysing[-1][1] == f"Analysing every symbol ({n}/{n}) ..."
    assert all(a[0] == "running" and a[2] == a[3] > 0 for a in analysing)   # the progress bar stays full, as before
    assert any(a[1].startswith("Measuring the setups' track record on past data (") for a in seen)
    assert f"Analysing every symbol: {n} of {n} done." in caplog.text
    assert seen[-1][0] == "done"


def test_prep_run_forbidden(monkeypatch, tmp_path):
    import algotrade.config as c
    monkeypatch.setattr(c, "ROOT", tmp_path)
    with pytest.raises(RuntimeError):
        run(FakeGroww(fail="Access Forbidden. required roles"), Store(tmp_path / "m.db"), CFG, RateLimiter(10**6, 10**7))
    st = json.loads((tmp_path / "data" / "prep_status.json").read_text())
    assert st["state"] == "failed" and "Free Trial" in st["message"]


def test_share_universe_filters_eq():
    u = share_universe(FakeGroww().get_all_instruments())
    assert set(u["symbol"]) == {"ABC", "XYZ", "PENNY"}


def _cash(sym, series_, itype="EQ", lot="1", name=None):
    return dict(exchange="NSE", segment="CASH", instrument_type=itype, underlying_symbol=None, lot_size=lot,
                expiry_date=None, exchange_token=str(abs(hash(sym)) % 99999), series=series_, groww_symbol=f"NSE-{sym}",
                trading_symbol=sym, name=name or sym)


def test_share_universe_covers_every_nse_series_and_switches():
    inst = pd.DataFrame([_cash("RELIANCE", "EQ"), _cash("TTF", "BE"), _cash("ZCAT", "BZ"), _cash("SMEONE", "SM", lot="1200"),
                         _cash("NIFTYBEES", "EQ"), _cash("EMBASSY", "RR"), _cash("GOI2033", "GS"),
                         _cash("NIFTY", None, itype="IDX"), _cash("INDIAVIX", None, itype="IDX"),
                         {**_cash("RELIANCE", "EQ"), "exchange": "BSE", "groww_symbol": "BSE-RELIANCE"}])
    base = share_universe(inst, include_etfs=False)
    assert set(base["symbol"]) == {"RELIANCE", "TTF", "ZCAT"}          # NSE main board only; no REIT, bond, index
    every = share_universe(inst, include_etfs=True, include_sme=True).set_index("symbol")
    assert set(every.index) == {"RELIANCE", "TTF", "ZCAT", "SMEONE", "NIFTYBEES"}
    assert bool(every.loc["NIFTYBEES", "is_etf"]) and int(every.loc["SMEONE", "lot_size"]) == 1200
    assert every.loc["TTF", "series"] == "BE"


def test_share_qty_whole_lots_and_bad_numbers():
    budget = CFG["capital"] * CFG["risk"]["risk_per_trade_pct"] / 100
    q = share_qty(100, 99, CFG, lot=1200)
    assert q % 1200 == 0 and q >= 1200                                  # SME stocks trade in lots
    assert share_qty(100, 99, CFG) == int(budget // 1)
    for bad in ((float("nan"), 99), (100, 100), (None, 99), (100, float("inf"))):
        assert share_qty(*bad, CFG) == 0                                # "can't size", never a crash


def test_share_row_flags():
    a = analyse(series(drift=-0.004, seed=3, start=8))
    a["setup"] = "SHORT"
    row = build_share_row("CHEAP", a, False, CFG, series="BE")
    assert row["penny"] and row["t2t"] and row["action"].startswith("Watch")   # no intraday shorting of T2T stocks
    assert "delivery only" in row["reasons"]
    a2 = analyse(series(drift=0.004, seed=2))
    a2["turnover_cr"] = 0.01
    row2 = build_share_row("THIN", a2, False, CFG, series="SM", lot=1200)
    assert row2["sme"] and row2["low_liquidity"] and row2["lot"] == 1200 and row2["qty"] % 1200 == 0


def test_expensive_share_is_sized_not_hidden():
    a = analyse(series(drift=0.004, seed=2, start=200000))
    row = build_share_row("BIG", a, True, CFG)
    assert row["qty"] >= 1 and "fits_capital" not in row and "note" not in row


def test_settings_override(monkeypatch, tmp_path):
    import shutil

    import algotrade.config as c
    shutil.copy(c.ROOT / "config.yaml", tmp_path / "config.yaml")
    monkeypatch.setattr(c, "ROOT", tmp_path)
    c.save_settings(50000, 2.0, 4.0)
    cfg = c.load_config()
    assert cfg["capital"] == 50000 and cfg["risk"]["risk_per_trade_pct"] == 2.0


def test_classify_and_retry():
    from algotrade.prep import classify_error, with_retry

    class RL(Exception):
        code = "429"
    assert classify_error(RL("x")) == "rate_limit"
    assert classify_error(Exception("The request to the Groww API timed out")) == "timeout"
    assert classify_error(type("E", (Exception,), {"code": "404"})("nf")) == "no_data"
    calls, slept = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RL("too many")
        return "ok"
    assert with_retry(flaky, base_sleep=1, sleep=slept.append) == "ok" and len(slept) == 2 and slept[1] > slept[0]
    with pytest.raises(Exception):
        with_retry(lambda: (_ for _ in ()).throw(type("E", (Exception,), {"code": "404"})("nf")), sleep=slept.append)


def test_prep_run_recovers_from_rate_limits(monkeypatch, tmp_path):
    import algotrade.config as c
    import algotrade.prep as prep
    monkeypatch.setattr(c, "ROOT", tmp_path)
    monkeypatch.setattr(prep, "RETRY_BASE_SLEEP", 0.0)
    monkeypatch.setattr(prep, "RETRY_PAUSE", 0.0)

    class Flaky(FakeGroww):
        n = 0

        def get_historical_candles(self, **kw):
            Flaky.n += 1
            if Flaky.n % 2 == 0:
                e = Exception("rate limit exceeded")
                e.code = "429"
                raise e
            return super().get_historical_candles(**kw)

    store = Store(tmp_path / "m.db")
    cfg = {**CFG, "shares": {**CFG["shares"], "min_turnover_cr": 0, "backtest_days": 10}}
    run(Flaky(), store, cfg, RateLimiter(10**6, 10**7))
    st = json.loads((tmp_path / "data" / "prep_status.json").read_text())
    assert st["state"] == "done" and "had no data" not in st["message"]


def test_short_history_with_benchmark_does_not_crash():
    a = analyse(series(n=60, seed=3), series(n=260, seed=5))
    assert a is not None and a["rs60"] is None


def test_one_bad_symbol_does_not_stop_the_plan(monkeypatch, tmp_path):
    import algotrade.config as c
    import algotrade.prep as prep
    monkeypatch.setattr(c, "ROOT", tmp_path)
    real = prep.analyse

    def boom(df, bench=None):
        if abs(float(df["close"].iloc[-1]) - float(FakeGroww().data["XYZ"]["close"].iloc[-1])) < 1e-6:
            raise TypeError("unsupported operand type(s) for -: 'NoneType' and 'float'")
        return real(df, bench)
    monkeypatch.setattr(prep, "analyse", boom)
    store = Store(tmp_path / "m.db")
    cfg = {**CFG, "shares": {**CFG["shares"], "min_turnover_cr": 0, "backtest_days": 10}}
    run(FakeGroww(), store, cfg, RateLimiter(10**6, 10**7))
    assert json.loads((tmp_path / "data" / "prep_status.json").read_text())["state"] == "done"
    assert "XYZ" not in set(store.latest_plan()[3].get("symbol", []))


def test_every_share_gets_a_row():
    a = analyse(series(drift=0.0, seed=8))
    a["setup"] = "NONE"
    row = build_share_row("FLAT", a, False, CFG)
    assert row["action"].startswith("Watch")


def test_futures_view_buildups():
    from algotrade.prep import futures_view

    def f(c0, c1, oi0, oi1):
        return pd.DataFrame({"time": [1, 2], "open": [c0, c1], "high": [c0, c1], "low": [c0, c1], "close": [c0, c1],
                             "volume": [1, 1], "oi": [oi0, oi1]})
    assert futures_view(f(100, 101, 10, 12), 100.5)["buildup"] == "Long buildup"
    assert futures_view(f(100, 99, 10, 12), None)["buildup"] == "Short buildup"
    assert futures_view(f(100, 101, 12, 10), None)["buildup"] == "Short covering"
    assert futures_view(f(100, 99, 12, 10), None)["buildup"] == "Long unwinding"
    assert futures_view(f(100, 101, 10, 12), 100.0)["basis_pct"] == 1.0


def test_commodities_best_effort():
    from algotrade.prep import build_commodities, commodity_universe

    inst = pd.DataFrame([
        dict(exchange="MCX", segment="COMMODITY", instrument_type="FUT", underlying_symbol="CRUDEOIL",
             trading_symbol="CRUDEOIL26JANFUT", groww_symbol="MCX-CRUDEOIL-X", expiry_date="2099-01-19", lot_size="100"),
        dict(exchange="MCX", segment="COMMODITY", instrument_type="FUT", underlying_symbol="CRUDEOIL",
             trading_symbol="CRUDEOIL26FEBFUT", groww_symbol="MCX-CRUDEOIL-Y", expiry_date="2099-02-19", lot_size="100"),
        dict(exchange="MCX", segment="COMMODITY", instrument_type="CE", underlying_symbol="CRUDEOIL",
             trading_symbol="X", groww_symbol="X", expiry_date="2099-01-19", lot_size="100"),
    ])
    cu = commodity_universe(inst, datetime(2026, 12, 10).date())
    assert list(cu["contract"]) == ["CRUDEOIL26JANFUT"] and cu["has_options"].iloc[0]

    class G:
        def get_historical_candles(self, **kw):
            d = series(seed=4, drift=0.003, start=6000)
            d["oi"] = np.arange(len(d)) + 1000
            return {"candles": [list(r) for r in zip((d["time"].astype("int64") // 10**9), d.open, d.high, d.low,
                                                     d.close, d.volume, d.oi)]}

    class Refuse:
        def get_historical_candles(self, **kw):
            e = Exception("bad request")
            e.code = "400"
            raise e
    now = datetime(2026, 12, 10, 16, 0, tzinfo=IST)
    out = build_commodities(G(), inst, now, RateLimiter(10**6, 10**7))
    assert len(out) == 1 and out["commodity"].iloc[0] == "CRUDEOIL" and out["oi_buildup"].iloc[0] == "Long buildup"
    assert build_commodities(Refuse(), pd.concat([inst] * 1), now, RateLimiter(10**6, 10**7)).empty


def test_etf_detection():
    from algotrade.prep import is_etf
    for s_ in ["NIFTYBEES", "PSUBNKBEES", "BANKBETA", "SILVERBETA", "ITBEES", "GOLDETF", "MON100", "SETFNIF50"]:
        assert is_etf(s_), s_
    for s_ in ["RELIANCE", "TCS", "HDFCBANK", "BEL", "TATASTEEL"]:
        assert not is_etf(s_), s_
    assert is_etf("XYZ", "Nippon India ETF Nifty")
