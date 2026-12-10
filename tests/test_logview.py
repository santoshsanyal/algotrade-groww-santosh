from algotrade.logview import parse

LOG = """/x/urllib3/__init__.py:35: NotOpenSSLWarning: urllib3 v2 only supports OpenSSL 1.1.1+
  warnings.warn(
Ready to Groww!
2026-12-10 15:51:41,123 INFO Loaded the F&O list: 224 symbols with options.
2026-12-10 15:51:44,001 WARNING SIGNAL: BUY CE NIFTY24500CE near ₹120.00
2026-12-10 15:52:00,000 ERROR Plan build failed: boom
Traceback (most recent call last):
  File "x.py", line 1
RuntimeError: boom
"""


def test_parse_levels_noise_and_tracebacks():
    df = parse(LOG, "Collector")
    assert list(df["level"]) == ["INFO", "INFO", "SIGNAL", "ERROR"]
    assert df["message"].iloc[0] == "Connected to Groww."
    assert "RuntimeError: boom" in df["message"].iloc[3]
    assert not df["message"].str.contains("NotOpenSSLWarning").any()
