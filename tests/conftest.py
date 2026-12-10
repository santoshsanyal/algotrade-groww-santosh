import pytest


@pytest.fixture(autouse=True)
def _no_retry_sleeps(monkeypatch):
    import algotrade.prep as prep
    monkeypatch.setattr(prep, "RETRY_BASE_SLEEP", 0.0)
    monkeypatch.setattr(prep, "RETRY_PAUSE", 0.0)
