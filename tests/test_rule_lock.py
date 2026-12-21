"""Mid-day rules lock (algotrade/rule_lock.py): while the market is open, a change that adds risk or trades waits
for the close; a change that lowers risk applies at once; outside market hours everything applies at once."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_e2e import home  # noqa: F401  (fixture)

from algotrade import config, paper, rule_lock
from algotrade.timeutil import IST

NOON = datetime(2026, 12, 18, 12, 32, tzinfo=IST)          # a Friday, market open
CLOSED = datetime(2026, 12, 18, 15, 31, tzinfo=IST)
NEXT_MORNING = datetime(2026, 12, 21, 10, 0, tzinfo=IST)   # Monday, market open


@pytest.mark.parametrize("key,old,new,ok", [
    ("risk_per_trade_pct", 1.0, 50.0, False), ("risk_per_trade_pct", 50.0, 1.0, True),
    ("capital", 1e6, 5e6, False), ("daily_max_loss_pct", 3.0, 2.0, True),
    ("max_trades_per_day", 4, 8, False), ("max_open_positions", 4, 2, True),
    ("paper_use_track_record", True, False, False), ("paper_use_track_record", False, True, True),
    ("paper_levels", ["ORB", "MOVE"], ["ORB", "MOVE", "RANGE"], False), ("paper_levels", ["ORB", "MOVE"], ["MOVE"], True),
    ("paper_stop_after_losses", 2, 0, False), ("paper_stop_after_losses", 2, 1, True), ("paper_stop_after_losses", 0, 3, True),
    ("paper_max_lots", 10, 0, False), ("paper_max_lots", 10, 4, True),
    ("paper_max_cost_r", 0.1, 0.5, False), ("paper_gap_allowance_r", 0.25, 0.1, False),
    ("paper_last_entry", "14:30", "15:00", False), ("paper_last_entry", "14:30", "13:00", True),
    ("paper_again_after_win", False, True, False), ("paper_again_after_win", True, False, True),
    ("paper_trail_r", 1.0, 0.0, False), ("paper_target_r", 2.0, 3.0, False),
    ("paper_protect_rupees", 0.0, 500.0, False), ("paper_profit_rupees", 1000.0, 0.0, False)])
def test_what_counts_as_lowering_risk(key, old, new, ok):
    assert rule_lock.safer(key, old, new) is ok


def test_exits_in_rupees_wait_mid_day_and_read_in_rupees(home):  # noqa: F811
    out = rule_lock.save(config.load_config(), {"paper_protect_rupees": 500, "paper_profit_rupees": 0}, NOON)
    assert out["held"] == [{"key": "paper_protect_rupees", "label": "Break-even at ₹ profit", "old": "off",
                            "new": "₹500 profit"}] and out["applied"] == []          # 0 → 0 changes nothing
    assert paper.rules_from(config.load_config()).protect_rupees == 0                     # today keeps its exits


def test_outside_market_hours_everything_applies_at_once(home):  # noqa: F811
    cfg = config.load_config()
    now, later = rule_lock.split(cfg, {"risk_per_trade_pct": 50, "paper_use_track_record": False}, CLOSED)
    assert now == {"risk_per_trade_pct": 50, "paper_use_track_record": False} and later == {}


def test_mid_day_a_bigger_risk_waits_and_a_smaller_one_applies(home):  # noqa: F811
    cfg = config.load_config()
    out = rule_lock.save(cfg, {"capital": 100000, "risk_per_trade_pct": 50, "daily_max_loss_pct": 2,
                               "include_etfs": True, "paper_enabled": False}, NOON)
    s = config.read_settings()
    assert s["daily_max_loss_pct"] == 2 and "risk_per_trade_pct" not in s                  # lower: now; higher: later
    assert s["include_etfs"] is True and s["paper_enabled"] is False                       # not paper rules: now
    assert [c["key"] for c in out["held"]] == ["risk_per_trade_pct"] and out["held"][0]["new"] == "50%"
    assert [c["key"] for c in out["applied"]] == ["daily_max_loss_pct"]                    # unchanged capital: not listed
    assert config.load_config()["risk"]["risk_per_trade_pct"] == 1.0                      # today keeps its risk
    v = rule_lock.view(config.load_config())
    assert v["day"] == "2026-12-18" and v["changes"] == [
        {"key": "risk_per_trade_pct", "label": "Risk per trade", "old": "1%", "new": "50%"}]


def test_waiting_changes_merge_and_the_latest_change_wins(home):  # noqa: F811
    cfg = config.load_config()
    rule_lock.save(cfg, {"paper_use_track_record": False, "risk_per_trade_pct": 5}, NOON)
    rule_lock.save(cfg, {"risk_per_trade_pct": 2}, NOON)                                    # still bigger: waits
    assert rule_lock.read_pending()["values"] == {"paper_use_track_record": False, "risk_per_trade_pct": 2}
    rule_lock.save(cfg, {"risk_per_trade_pct": 0.5}, NOON)                                  # smaller: now, and replaces
    assert rule_lock.read_pending()["values"] == {"paper_use_track_record": False}
    assert config.read_settings()["risk_per_trade_pct"] == 0.5


def test_waiting_changes_apply_after_the_close_or_the_next_day(home):  # noqa: F811
    cfg = config.load_config()
    rule_lock.save(cfg, {"paper_use_track_record": False, "max_trades_per_day": 8}, NOON)
    assert rule_lock.apply_if_due(cfg, NOON.replace(hour=15, minute=0)) is None             # still open: waits
    assert rule_lock.apply_if_due(cfg, CLOSED) == {"paper_use_track_record": False, "max_trades_per_day": 8}
    c = config.load_config()
    assert c["paper"]["use_track_record"] is False and c["risk"]["max_trades_per_day"] == 8
    assert rule_lock.read_pending() == {} and rule_lock.view(c) is None
    rule_lock.save(c, {"max_trades_per_day": 10}, NOON)                                     # app off at the close:
    assert rule_lock.due(c, NEXT_MORNING) and rule_lock.apply_if_due(c, NEXT_MORNING)       # applies next morning
    assert config.load_config()["risk"]["max_trades_per_day"] == 10


def test_cancel_drops_the_waiting_changes(home):  # noqa: F811
    cfg = config.load_config()
    rule_lock.save(cfg, {"risk_per_trade_pct": 50}, NOON)
    assert rule_lock.cancel() is True and rule_lock.read_pending() == {} and rule_lock.cancel() is False
    assert rule_lock.apply_if_due(cfg, CLOSED) is None and config.load_config()["risk"]["risk_per_trade_pct"] == 1.0
