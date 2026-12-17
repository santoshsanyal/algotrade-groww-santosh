"""Loaders: parsing, date filtering, API keys from the environment only, and the local cache. No network."""

from __future__ import annotations

import pandas as pd
import pytest

from algo_strategies import data


class FakeResponse:
    def __init__(self, payload, status: int = 200):
        self.payload, self.status_code, self.ok = payload, status, status < 400

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload, status: int = 200):
        self.payload, self.status, self.calls = payload, status, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        return FakeResponse(self.payload, self.status)


TWELVE = {"status": "ok", "values": [
    {"datetime": "2020-01-03", "open": "3", "high": "4", "low": "2", "close": "3.5", "volume": "30"},
    {"datetime": "2020-01-02", "open": "2", "high": "3", "low": "1", "close": "2.5", "volume": "20"},
    {"datetime": "2019-12-31", "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "10"},
]}


def test_twelvedata_parses_sorts_and_filters(monkeypatch):
    monkeypatch.setenv(data.TWELVE_DATA_KEY_ENV, "test-key")
    s = FakeSession(TWELVE)
    df = data.load_twelvedata("AAPL", start="2020-01-01", session=s)
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert list(df.index) == [pd.Timestamp("2020-01-02"), pd.Timestamp("2020-01-03")]
    assert df["close"].dtype == float and df["close"].tolist() == [2.5, 3.5]
    url, params = s.calls[0]
    assert url.endswith("/time_series") and params["apikey"] == "test-key" and params["outputsize"] == 5000


def test_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv(data.TWELVE_DATA_KEY_ENV, raising=False)
    with pytest.raises(data.DataError, match="TWELVE_DATA_API_KEY"):
        data.load_twelvedata("AAPL", session=FakeSession(TWELVE))


def test_api_errors_never_show_the_key(monkeypatch):
    monkeypatch.setenv(data.TWELVE_DATA_KEY_ENV, "secret-123")
    with pytest.raises(data.DataError) as e:
        data.load_twelvedata("AAPL", session=FakeSession({"status": "error", "message": "bad symbol"}))
    assert "bad symbol" in str(e.value) and "secret-123" not in str(e.value)
    with pytest.raises(data.DataError) as e:
        data.load_twelvedata("AAPL", session=FakeSession({}, status=401))
    assert "401" in str(e.value) and "secret-123" not in str(e.value)


def test_alphavantage_parses_numbered_columns(monkeypatch):
    monkeypatch.setenv(data.ALPHA_VANTAGE_KEY_ENV, "k")
    payload = {"Meta Data": {}, "Time Series (Daily)": {
        "2020-01-03": {"1. open": "3", "2. high": "4", "3. low": "2", "4. close": "3.5", "5. volume": "30"},
        "2020-01-02": {"1. open": "2", "2. high": "3", "3. low": "1", "4. close": "2.5", "5. volume": "20"},
    }}
    df = data.load_alphavantage("AAPL", session=FakeSession(payload))
    assert df["close"].tolist() == [2.5, 3.5] and df.index.is_monotonic_increasing
    with pytest.raises(data.DataError, match="rate limit"):
        data.load_alphavantage("AAPL", session=FakeSession({"Note": "rate limit"}))


def test_alphavantage_indicator(monkeypatch):
    monkeypatch.setenv(data.ALPHA_VANTAGE_KEY_ENV, "k")
    payload = {"Technical Analysis: STOCH": {"2020-01-03": {"SlowK": "70", "SlowD": "60"},
                                             "2020-01-02": {"SlowK": "50", "SlowD": "40"}}}
    df = data.fetch_alphavantage_indicator("AAPL", "STOCH", session=FakeSession(payload), fastkperiod=14)
    assert df["SlowK"].tolist() == [50.0, 70.0]


def test_csv_roundtrip_and_normalize(tmp_path, ohlcv):
    raw = ohlcv.rename(columns=str.title).reset_index().rename(columns={"datetime": "Date"})
    path = tmp_path / "p.csv"
    raw.to_csv(path, index=False)
    df = data.load_csv(path, start="2018-02-01", end="2018-03-01")
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df.index.min() >= pd.Timestamp("2018-02-01") and df.index.max() <= pd.Timestamp("2018-03-01")
    pd.testing.assert_frame_equal(df, ohlcv.loc["2018-02-01":"2018-03-01"], check_freq=False)


def test_get_prices_uses_the_cache(tmp_path, monkeypatch, ohlcv):
    monkeypatch.setenv(data.CACHE_ENV, str(tmp_path))
    calls = []

    def fake_yf(symbol, start=None, end=None):
        calls.append(symbol)
        return ohlcv

    monkeypatch.setattr(data, "load_yfinance", fake_yf)
    a = data.get_prices("AAPL", start="2018-01-01", source="yfinance")
    b = data.get_prices("AAPL", start="2018-06-01", end="2018-12-31", source="yfinance")
    assert calls == ["AAPL"] and len(a) == len(ohlcv)
    assert b.index.min() >= pd.Timestamp("2018-06-01") and b.index.max() <= pd.Timestamp("2018-12-31")
    assert (tmp_path / "yfinance_AAPL_1day.csv").exists()
    data.get_prices("AAPL", start="2018-01-01", source="yfinance", refresh=True)
    assert calls == ["AAPL", "AAPL"]


def test_unknown_source():
    with pytest.raises(data.DataError, match="Unknown source"):
        data.resolve_source("bloomberg")
