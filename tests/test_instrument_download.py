"""Groww's instrument list is downloaded with a time limit (algotrade/instruments.py: download). The Groww SDK's own
download waits for ever, and one stalled connection kept the collector stuck after the close, so the next day's
plan wasn't built."""
import sys
import threading
import time
import types

import pandas as pd
import pytest

from algotrade import instruments

CSV = b"exchange,exchange_token,trading_symbol,segment,instrument_type,lot_size\nNSE,2885,RELIANCE,CASH,EQ,1\n"


class Plain:
    """Like the test market: get_all_instruments() only."""

    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def get_all_instruments(self):
        self.calls += 1
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if isinstance(a, str) and a == "hang":
            threading.Event().wait()          # a download that never ends
        return a


class Sdk:
    """Like the Groww SDK: a class constant with the file's address and the list kept on the client."""
    INSTRUMENT_CSV_URL = "https://example.invalid/instrument.csv"

    def __init__(self):
        self.instruments = None

    def get_all_instruments(self):
        raise AssertionError("the SDK's own download (no time limit) must not be used")


def fake_requests(monkeypatch, answers):
    """A stand-in for the requests module: each get() takes the next answer (bytes, an error, or "slow")."""
    calls = []

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size):
            if self.body == "slow":
                for _ in range(50):
                    time.sleep(0.02)
                    yield b"x"
                return
            yield from (self.body[i:i + 7] for i in range(0, len(self.body), 7))

    def get(url, timeout=None, stream=False):
        calls.append({"url": url, "timeout": timeout, "stream": stream})
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return Response(a)

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=get))
    return calls


def test_a_plain_client_is_asked_once():
    df = pd.DataFrame({"a": [1]})
    g = Plain([df])
    assert instruments.download(g) is df and g.calls == 1


def test_a_download_that_hangs_gives_up_instead_of_waiting_for_ever():
    g = Plain(["hang", "hang"])
    t = time.monotonic()
    with pytest.raises(RuntimeError, match="could not be downloaded in 2 tries"):
        instruments.download(g, tries=2, total_s=0.2, pause_s=0)
    assert time.monotonic() - t < 3 and g.calls == 2


def test_a_failed_try_is_tried_again(caplog):
    df = pd.DataFrame({"a": [1]})
    g = Plain([ConnectionError("reset by peer"), df])
    assert instruments.download(g, pause_s=0) is df and g.calls == 2
    assert "try 1 of 3 failed (ConnectionError: reset by peer)" in caplog.text


def test_the_sdk_file_is_read_as_text_with_time_limits_and_kept_on_the_client(monkeypatch):
    calls = fake_requests(monkeypatch, [CSV])
    g = Sdk()
    df = instruments.download(g)
    assert list(df.columns) == ["exchange", "exchange_token", "trading_symbol", "segment", "instrument_type", "lot_size"]
    assert df["exchange_token"].iloc[0] == "2885" and df["lot_size"].iloc[0] == "1"       # text, as the SDK reads it
    assert g.instruments is df                                    # the SDK's other calls use it, no second download
    assert calls == [{"url": Sdk.INSTRUMENT_CSV_URL, "timeout": (instruments.CONNECT_S, instruments.READ_S), "stream": True}]
    assert instruments.download(g) is df and len(calls) == 1


def test_a_stalled_or_slow_sdk_download_is_retried_then_reported(monkeypatch):
    calls = fake_requests(monkeypatch, [TimeoutError("read timed out"), "slow", CSV])
    g = Sdk()
    assert len(instruments.download(g, total_s=0.2, pause_s=0)) == 1 and len(calls) == 3   # third try works
    fake_requests(monkeypatch, [TimeoutError("read timed out")] * 2)
    with pytest.raises(RuntimeError, match="TimeoutError: read timed out"):
        instruments.download(Sdk(), tries=2, pause_s=0)
