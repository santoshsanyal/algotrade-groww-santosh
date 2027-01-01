"""Every Groww call gets a time limit: Groww's client waits for ever for an answer unless the caller sets one."""
import inspect
import socket
import sys
import threading
import time
import types

import pytest

from algotrade import auth


class SdkLike:
    """Shaped like growwapi.GrowwAPI: plain methods with `timeout=None` last, and a class-level CSV URL."""

    INSTRUMENT_CSV_URL = "https://example.invalid/instruments.csv"

    def __init__(self, token):
        self.token, self.instruments, self.seen = token, None, []

    def get_option_chain(self, exchange, underlying, expiry_date, timeout=None):
        self.seen.append(("chain", timeout))
        return {"underlying_ltp": 100.0}

    def get_ltp(self, segment, exchange_trading_symbols, timeout=None):
        self.seen.append(("ltp", timeout))
        return {}

    def get_instrument_by_groww_symbol(self, groww_symbol):
        return {"groww_symbol": groww_symbol}

    @staticmethod
    def get_access_token(api_key, secret=None):
        return "token"

    @property
    def busy(self):
        raise AssertionError("properties are left alone")


def test_every_groww_call_gets_a_time_limit():
    g = auth.with_time_limits(SdkLike("t"), 30)
    assert type(g) is SdkLike                       # instruments.download still recognises the Groww SDK
    assert g.get_option_chain(exchange="NSE", underlying="NIFTY", expiry_date="2027-01-06")["underlying_ltp"] == 100
    g.get_option_chain("NSE", "NIFTY", "2027-01-06", timeout=5)      # a limit the caller sets is kept
    g.get_option_chain("NSE", "NIFTY", "2027-01-06", 7)              # also when given by position
    g.get_ltp("CASH", ("NSE_NIFTY",))
    g.get_ltp(segment="CASH", exchange_trading_symbols=("NSE_NIFTY",), timeout=None)   # None means none was set
    assert g.seen == [("chain", 30), ("chain", 5), ("chain", 7), ("ltp", 30), ("ltp", 30)]
    assert g.get_instrument_by_groww_symbol("NSE-ABC") == {"groww_symbol": "NSE-ABC"}   # takes no timeout: as it was
    assert g.get_access_token("k") == "token"
    assert "timeout" in inspect.signature(g.get_option_chain).parameters
    g.instruments = "list"
    assert g.instruments == "list"


def test_the_client_the_app_logs_in_with_has_time_limits(monkeypatch):
    sdk = types.ModuleType("growwapi")
    sdk.GrowwAPI = SdkLike
    monkeypatch.setitem(sys.modules, "growwapi", sdk)
    monkeypatch.setattr(auth, "get_access_token", lambda *a, **k: "t")
    g = auth.get_client()
    g.get_option_chain(exchange="NSE", underlying="NIFTY", expiry_date="2027-01-06")
    assert g.seen == [("chain", auth.REQUEST_TIMEOUT_S)]


def test_a_request_that_never_gets_an_answer_gives_up(monkeypatch):
    """Groww's real client against a server that takes the request and never answers, which is what held the plan
    build on 31 Dec 2026: it now gives up with Groww's timeout error, which the plan build and live data retry."""
    growwapi = pytest.importorskip("growwapi")
    from algotrade.prep import classify_error

    for k in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(k, "127.0.0.1,localhost")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    held = []

    def take_and_ignore():
        while True:
            try:
                held.append(srv.accept()[0])   # read nothing, answer nothing
            except OSError:
                return

    threading.Thread(target=take_and_ignore, daemon=True).start()
    try:
        g = growwapi.GrowwAPI.__new__(growwapi.GrowwAPI)   # skips the client's start-up call to Groww
        g.domain, g.token, g.instruments = f"http://127.0.0.1:{srv.getsockname()[1]}/v1", "t", None
        g = auth.with_time_limits(g, 0.5)
        t0 = time.monotonic()
        with pytest.raises(Exception) as e:
            g.get_option_chain(exchange="NSE", underlying="NIFTY", expiry_date="2027-01-06")
        assert time.monotonic() - t0 < 5
        assert classify_error(e.value) == "timeout"
    finally:
        srv.close()
        for c in held:
            c.close()
