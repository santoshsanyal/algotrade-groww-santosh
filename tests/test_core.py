from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from algotrade import indicators as ind
from algotrade.auth import next_expiry
from algotrade.candles import CandleBuilder, historical_to_frame
from algotrade.config import load_config
from algotrade.instruments import fno_universe
from algotrade.optionchain import chain_to_frame, max_pain, pcr, summary, window
from algotrade.ratelimit import RateLimiter
from algotrade.risk import DailyRiskGuard, affordable, lots_for_risk
from algotrade.timeutil import IST, is_market_open

CHAIN = {
    "underlying_ltp": 24512.0,
    "strikes": {
        str(k): {
            "CE": {"trading_symbol": f"NIFTY{k}CE", "ltp": max(1, 24500 - k + 100), "open_interest": oi_ce,
                   "volume": 10, "greeks": {"delta": 0.5, "iv": 12}},
            "PE": {"trading_symbol": f"NIFTY{k}PE", "ltp": max(1, k - 24500 + 100), "open_interest": oi_pe,
                   "volume": 10, "greeks": {"delta": -0.5, "iv": 13}},
        }
        for k, oi_ce, oi_pe in [(24300, 100, 900), (24400, 200, 700), (24500, 500, 500),
                                (24600, 800, 200), (24700, 1000, 100)]
    },
}


def test_chain_normalise_and_stats():
    spot, df = chain_to_frame(CHAIN)
    assert spot == 24512.0 and len(df) == 10
    s = summary(df, spot)
    assert s["atm"] == 24500
    assert s["support"] == 24300 and s["resistance"] == 24700
    assert pcr(df) == pytest.approx(2400 / 2600)
    assert max_pain(df) in {24400.0, 24500.0}
    assert set(window(df, spot, 1)["strike"]) == {24400, 24500, 24600}


def test_candle_builder():
    b = CandleBuilder(1)
    t0 = datetime(2026, 12, 10, 9, 15, 5, tzinfo=IST)
    assert b.add(t0, 100) is None
    b.add(t0 + timedelta(seconds=20), 105)
    b.add(t0 + timedelta(seconds=40), 98)
    closed = b.add(t0 + timedelta(seconds=60), 101)
    assert (closed.open, closed.high, closed.low, closed.close, closed.ticks) == (100, 105, 98, 98, 3)
    assert b.current.open == 101


def test_historical_frame_epoch_seconds():
    df = historical_to_frame({"candles": [[1765338300, 1, 2, 0.5, 1.5, 100], [1765338360, 1.5, 3, 1, 2, 50, 7]]})
    assert list(df.columns) == ["time", "open", "high", "low", "close", "volume", "oi"]
    assert str(df["time"].dt.tz) == "Asia/Kolkata"
    assert df["oi"].iloc[1] == 7


def test_indicators_basic():
    n = 60
    df = pd.DataFrame({
        "time": pd.date_range("2026-12-10 09:15", periods=n, freq="1min", tz=IST),
        "open": range(100, 100 + n), "high": [x + 1 for x in range(100, 100 + n)],
        "low": [x - 1 for x in range(100, 100 + n)], "close": range(100, 100 + n), "volume": [10] * n,
    })
    assert ind.rsi(df["close"]).iloc[-1] == 100.0          # only up moves
    assert ind.supertrend(df)["trend"].iloc[-1] == 1        # uptrend
    assert ind.vwap(df).iloc[-1] < df["close"].iloc[-1]
    assert ind.opening_range(df, 15) == (115.0, 99.0)


def test_risk_sizing_and_guard():
    assert lots_for_risk(100000, 1.0, 120, 100, 75) == 0      # 20*75=1500 > 1000 budget -> skip
    assert lots_for_risk(100000, 1.0, 120, 110, 50) == 2      # 10*50=500 per lot
    g = DailyRiskGuard(100000, 2.0, 3, day=date(2026, 12, 10))
    d = date(2026, 12, 10)
    g.record(-1500, d)
    assert g.can_trade(d)[0]
    g.record(-600, d)
    assert g.can_trade(d) == (False, "daily loss limit reached")
    assert g.can_trade(date(2026, 12, 11))[0]               # resets next day


def test_rate_limiter_caps_per_second():
    t = [0.0]
    slept = []
    rl = RateLimiter(2, 100, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    for _ in range(3):
        rl.acquire()
    assert slept and slept[0] == pytest.approx(1.0)


def test_token_expiry_and_market_hours():
    cfg = load_config()
    assert next_expiry(datetime(2026, 12, 10, 5, 0, tzinfo=IST)).day == 10
    assert next_expiry(datetime(2026, 12, 10, 7, 0, tzinfo=IST)).day == 11
    assert is_market_open(cfg, datetime(2026, 12, 10, 10, 0, tzinfo=IST))
    assert not is_market_open(cfg, datetime(2026, 12, 12, 10, 0, tzinfo=IST))   # Saturday


def test_fno_universe():
    inst = pd.DataFrame([
        dict(exchange="NSE", segment="FNO", instrument_type="CE", underlying_symbol="NIFTY", strike_price="24500",
             lot_size="75", expiry_date="2026-12-15", underlying_exchange_token="26000"),
        dict(exchange="NSE", segment="FNO", instrument_type="PE", underlying_symbol="NIFTY", strike_price="24500",
             lot_size="75", expiry_date="2026-12-29", underlying_exchange_token="26000"),
        dict(exchange="NSE", segment="FNO", instrument_type="CE", underlying_symbol="RELIANCE", strike_price="1500",
             lot_size="500", expiry_date="2026-12-29", underlying_exchange_token="2885"),
        dict(exchange="NSE", segment="FNO", instrument_type="CE", underlying_symbol="OLD", strike_price="10",
             lot_size="1", expiry_date="2026-11-01", underlying_exchange_token="1"),
    ])
    u = fno_universe(inst, load_config(), today=date(2026, 12, 10))
    assert list(u["underlying"]) == ["NIFTY", "RELIANCE"]
    assert u.iloc[0]["nearest_expiry"] == date(2026, 12, 15) and u.iloc[0]["lot_size"] == 75


def test_affordability_for_small_account():
    assert affordable(10000, 80, 110, 65)          # ₹7,150 for one lot fits
    assert not affordable(10000, 80, 40, 500)      # ₹20,000 for one stock-option lot does not


def test_forbidden_gate_pauses_after_first_403():
    from algotrade.access import ForbiddenGate, is_forbidden

    e = Exception("Access Forbidden. Your API token does not have the required roles or is invalid.")
    assert is_forbidden(e) and not is_forbidden(Exception("timeout"))
    g = ForbiddenGate()
    assert g.ok("option chain")
    assert g.hit("option chain", e) and not g.ok("option chain")
    assert not g.hit("historical", Exception("timeout")) and g.ok("historical")


def test_totp_secret_cleanup():
    from algotrade.config import SecretError, clean_totp_secret

    assert clean_totp_secret(' "jbsw y3dp-ehpk 3pxp" ') == "JBSWY3DPEHPK3PXP"
    assert clean_totp_secret("otpauth://totp/Groww:me?secret=JBSWY3DPEHPK3PXP&issuer=Groww") == "JBSWY3DPEHPK3PXP"
    for bad in ["123456", "eyJraWQiOiJaTUtjVXciLCJhbGciOiJFUzI1NiJ9.abc", "SHORT"]:
        with pytest.raises(SecretError) as ei:
            clean_totp_secret(bad)
        assert bad not in str(ei.value)          # never echo the secret back
