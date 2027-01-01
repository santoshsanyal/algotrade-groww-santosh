"""🧾 Paper trading (algotrade/paper.py): simulated trades on the alerts, with strict risk limits. No orders."""
import json
import random
import re
import sys
from dataclasses import replace
from datetime import datetime
from datetime import time as dtime
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from mockgroww import MockGroww  # noqa: E402
from test_e2e import _orb_path, _ticks, at_open, collector, home  # noqa: E402,F401  (fixtures)

import algotrade.config as config  # noqa: E402
from algotrade import paper  # noqa: E402
from algotrade.paper import Day, Position, Rules, loss_at_stop  # noqa: E402
from algotrade.ratelimit import RateLimiter  # noqa: E402
from algotrade.storage import Store  # noqa: E402
from algotrade.timeutil import IST  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
RULES = Rules(capital=100000, risk_per_trade=1000, daily_max_loss=3000, max_trades=2, max_open=1)
SIG = dict(underlying="NIFTY", kind="ORB", action="BUY CE", trading_symbol="NIFTY24500CE", entry=100.0,
           stop_loss=94.0, lot_size=65)
T0 = "2026-12-10T10:00:00+05:30"
TEN = dtime(10, 0)


def take(rules=RULES, sig=None, lots=None, day=None) -> tuple[Day, Position]:
    d = day or Day(rules, "2026-12-10")
    s = {**SIG, **(sig or {})}
    n, why, code = d.decide(s, TEN)
    assert lots or n, why
    return d, d.open_position(s, lots or n, T0, note=why)


def bar(p, o, h, lo, c, i=1):
    p.step(f"2026-12-10T10:{5 * i:02d}:00+05:30", o, h, lo, c)


# ---- managing one trade ---------------------------------------------------------------------------------
def test_stop_loss_caps_the_loss_at_the_risk_per_trade():
    d, p = take()
    assert p.lots >= 1 and p.target == pytest.approx(100 + 2 * 6)
    assert p.risk_rupees <= RULES.risk_per_trade
    bar(p, 100, 101, 95, 96)
    assert p.status == "open"
    bar(p, 96, 97, 93, 93.5, 2)                       # through the stop: sold at the stop, not at the low
    assert p.status == "closed" and p.reason == "stop-loss" and p.legs[-1]["price"] == 94.0
    assert p.net() == pytest.approx(-p.risk_rupees, abs=0.01) and -p.net() <= RULES.risk_per_trade
    assert p.r_mult() == pytest.approx(-1.0)


def test_a_candle_touching_stop_and_target_counts_the_stop():
    _, p = take()
    bar(p, 100, 115, 93, 110)
    assert p.reason == "stop-loss" and p.net() < 0


def test_gap_below_the_stop_sells_at_the_open():
    _, p = take()
    bar(p, 90, 91, 89, 90)
    assert p.reason == "stop-loss (gap)" and p.legs[-1]["price"] == 90
    assert -p.net() > p.risk_rupees                   # a gap is the one way to lose more than planned


def test_target_books_two_r():
    _, p = take(lots=1)
    bar(p, 101, 113, 100.5, 112)
    assert p.reason == "target" and p.legs[-1]["price"] == 112
    assert 1.2 < p.r_mult() < 2.0                     # 2R before slippage and charges, which take a good bite


def test_break_even_half_booking_and_trailing():
    d, p = take(sig={"stop_loss": 97.0}, lots=2)      # R = 3
    bar(p, 100, 103.2, 99.5, 102.5)                   # +1R: half booked at 103, stop to break-even
    assert p.be_done and len(p.legs) == 1 and p.legs[0]["qty"] == 65 and p.legs[0]["price"] == 103.0
    assert p.stop == p.be_price and 100 < p.be_price < 103
    assert p.stop_kind() == "break-even stop" and p.worst_case() > 0     # can no longer lose (gaps aside)
    bar(p, 102.5, 105, 102, 104.8, 2)                 # best 105: stop trails 1R behind it
    assert p.stop == pytest.approx(102.0) and p.stop_kind() == "trailing stop"
    bar(p, 104.8, 104.9, 101, 101.5, 3)
    assert p.status == "closed" and p.reason == "trailing stop" and p.legs[-1]["price"] == 102.0
    assert p.net() > 0 and [m["why"] for m in p.stop_moves] == ["break-even", "trailing"]


def test_break_even_stop_gives_back_about_nothing():
    _, p = take(sig={"stop_loss": 97.0}, lots=1)
    bar(p, 100, 103.1, 99.5, 102)
    assert p.be_done and len(p.legs) == 0             # 1 lot can't be split
    bar(p, 102, 102.2, 99, 99.5, 2)
    assert p.reason == "break-even stop" and abs(p.net()) < 2


def test_stop_raised_inside_a_candle_counts_when_it_closes_below():
    """Up to +1R (stop to break-even), then down to close below break-even in the same candle: the price crossed
    the new stop after it was set, so the trade is out at break-even, not at a later, lower open."""
    _, p = take(sig={"stop_loss": 97.0}, lots=1)
    bar(p, 100, 103.5, 99.0, 99.2)
    assert p.status == "closed" and p.reason == "break-even stop" and abs(p.net()) < 2


def test_live_ticks_sell_at_the_price_seen():
    _, p = take(sig={"stop_loss": 97.0}, lots=1)
    for px in (101, 102.5, 103.4, 105.5, 102.4):
        p.step(T0, px, px, px, px, tick=True)
    assert p.status == "closed" and p.reason == "trailing stop" and p.legs[-1]["price"] == 102.4
    assert p.stop == pytest.approx(102.5)


# ---- fills like live prices (replays) ----------------------------------------------------------------------
def test_a_stop_hit_inside_a_candle_sells_below_it_in_replays():
    """Live prices jump past a stop, so a replay sells 1.5% below it on the tick, but never below the candle's low.
    A gap still sells at the open, and a live price is sold where it is seen."""
    slip = replace(RULES, stop_slip=0.015)
    _, p = take(slip, lots=1)
    bar(p, 100, 101, 90, 91)                          # through the stop at 94 to 90
    assert p.reason == "stop-loss" and p.legs[-1]["price"] == 92.55       # 94 less 1.5%, down to the tick
    assert -p.net() > p.risk_rupees                   # a little more than planned, like live
    _, p = take(slip, lots=1)
    bar(p, 100, 101, 93.5, 95)                        # only just through: sold at the low, not below it
    assert p.legs[-1]["price"] == 93.5
    _, p = take(slip, lots=1)
    bar(p, 90, 91, 89, 90)
    assert p.reason == "stop-loss (gap)" and p.legs[-1]["price"] == 90
    _, p = take(slip, lots=1)
    p.step(T0, 93.9, 93.9, 93.9, 93.9, tick=True)
    assert p.reason == "stop-loss" and p.legs[-1]["price"] == 93.9          # live: the price seen
    _, p = take(slip, sig={"stop_loss": 97.0}, lots=1)
    bar(p, 100, 103.1, 99.5, 102)                     # +1R: the stop moves to break-even ...
    be = p.stop
    bar(p, 102, 102.2, 99, 99.5, 2)                   # ... and the price falls through it
    assert p.reason == "break-even stop" and p.legs[-1]["price"] == paper.stop_sell_price(be, 0.015, 99)
    assert p.legs[-1]["price"] < be and p.net() < 0   # a break-even stop can lose a little, as it did live


def test_slippage_is_at_least_one_tick():
    r = replace(RULES, slippage_floor_ticks=1)
    assert r.slip_for(100) == pytest.approx(0.005)    # 0.5% of ₹100 is more than a tick
    assert r.slip_for(2) == pytest.approx(0.025)      # a ₹2 option: one ₹0.05 tick is 2.5%
    p = Day(r, "2026-12-10").open_position({**SIG, "entry": 2.0, "stop_loss": 1.5}, 1, T0)
    assert p.slippage == pytest.approx(0.025) and p.fill == pytest.approx(2.05)
    assert paper.round_trip_cost(2.0, 65, r) > paper.round_trip_cost(2.0, 65, RULES)
    assert RULES.slip_for(2) == pytest.approx(0.005)  # off unless asked for


def test_replays_fill_like_live_by_default(home):  # noqa: F811
    cfg = config.load_config()
    r = paper.rules_from(cfg)
    assert r.stop_slip == pytest.approx(0.015) and r.slippage_floor_ticks == 1
    assert any("(at least 1 tick of ₹0.05)" in x for x in paper.describe(r))
    off = paper.rules_from({**cfg, "alert_test": {"stop_slip_pct": 0, "slippage_min_ticks": 0}})
    assert off.stop_slip == 0 and off.slippage_floor_ticks == 0


def test_position_survives_a_round_trip_to_the_database():
    _, p = take(sig={"stop_loss": 97.0}, lots=2)
    bar(p, 100, 103.2, 99.5, 102.5)
    q = Position.from_json(p.to_row()["data"])
    assert q.legs == p.legs and q.stop == p.stop and q.qty_open == p.qty_open and q.net() == pytest.approx(p.net())


# ---- exits set in rupees: exact prices, with slippage and charges ----------------------------------------------
BIG = replace(RULES, risk_per_trade=5000, daily_max_loss=15000)


def test_price_for_a_profit_is_the_exact_tick_where_it_is_reached():
    _, p = take(BIG, sig={"stop_loss": 97.0}, lots=4)
    for x in (0.0, 500.0, 1000.0, 2500.0):
        px = p.price_for_net(x)
        assert px == round(round(px / paper.TICK) * paper.TICK, 2)                     # a real price, on the tick
        assert p.net(mark=px) >= x > p.net(mark=round(px - paper.TICK, 2))             # the first tick that makes it
    assert abs(p.price_for_net(0.0) - p.be_price) <= paper.TICK + 1e-9
    bar(p, 100, 103.5, 99.5, 103)                     # +1R: half booked; what is left has its own price for ₹1,000
    px = p.price_for_net(1000.0)
    assert len(p.legs) == 1 and p.net(mark=px) >= 1000 > p.net(mark=round(px - paper.TICK, 2))
    p.close(T0, 104, "test")
    assert p.price_for_net(1000.0) is None


def test_sell_everything_at_a_profit_in_rupees():
    """₹1,000 profit: everything is sold at the first price that leaves the whole trade ₹1,000 up after slippage and
    charges, not a rupee less (and at most one tick's worth more)."""
    _, p = take(replace(BIG, protect_rupees=500.0, profit_rupees=1000.0, book_half=False), sig={"stop_loss": 90.0}, lots=4)
    plan = p.plan()
    assert plan["sell_why"] == "₹1,000 profit" and plan["protect_at"] < plan["sell_at"] < p.target
    bar(p, 100, plan["protect_at"], 99.5, plan["protect_at"] - 0.5)       # ₹500 up: stop to break-even, nothing sold
    assert p.be_done and p.stop == p.be_price and not p.legs
    bar(p, 103, 115, 102.5, 114, 2)                   # through the ₹1,000 price: sold there
    assert p.status == "closed" and p.reason == "₹1,000 profit" and p.legs == [
        {"time": p.legs[0]["time"], "qty": 260, "price": plan["sell_at"], "why": "₹1,000 profit"}]
    assert 1000 <= p.net() < 1000 + 260 * paper.TICK


def test_half_booked_at_a_profit_in_rupees_and_the_rest_cannot_lose():
    """Break-even at ₹500 profit with 4 lots: 2 lots sold at the exact ₹500 price and the stop moved to break-even.
    A fall back below the buy price then sells the rest at break-even, so the trade still ends up."""
    _, p = take(replace(BIG, protect_rupees=500.0), sig={"stop_loss": 90.0}, lots=4)
    at = p.plan()["protect_at"]
    assert p.net(mark=at) >= 500 > p.net(mark=round(at - paper.TICK, 2)) and at < p.entry + p.r_unit   # before +1R
    bar(p, 100, at + 0.2, 99.5, at)
    assert p.legs == [{"time": p.legs[0]["time"], "qty": 130, "price": at, "why": "booked 2 of 4 lots at ₹500 profit"}]
    assert p.stop == p.be_price and p.stop_kind() == "break-even stop" and p.worst_case() > 0
    bar(p, at, at + 0.1, 99, 99.5, 2)                 # back below the buy price: the rest goes at break-even
    assert p.status == "closed" and p.reason == "break-even stop" and p.legs[-1]["price"] == p.be_price
    assert p.net() > 0                                # the money paid is back, with the half's profit on top


def test_live_prices_book_half_at_the_price_seen_then_sell_at_the_profit():
    _, p = take(replace(BIG, protect_rupees=500.0, profit_rupees=1000.0), sig={"stop_loss": 90.0}, lots=4)
    plan = p.plan()
    for px in (101.0, plan["protect_at"] + 0.4):
        p.step(T0, px, px, px, px, tick=True)
    assert p.legs[0]["qty"] == 130 and p.legs[0]["price"] == round(plan["protect_at"] + 0.4, 2)   # the price seen
    at, why = p.exit_target()
    assert why == "₹1,000 profit" and at > plan["sell_at"]     # 2 lots left must go higher for the whole ₹1,000
    assert p.view()["sell_at"] == at
    p.step(T0, 119.0, 119.0, 119.0, 119.0, tick=True)          # a jump: sold at the ₹1,000 price, like a limit order
    assert p.status == "closed" and p.reason == "₹1,000 profit" and p.legs[-1]["price"] == at
    assert 1000 <= p.net() < 1000 + 130 * paper.TICK


def test_a_profit_level_past_the_target_never_fires():
    _, p = take(replace(BIG, protect_rupees=50000.0, profit_rupees=90000.0), sig={"stop_loss": 97.0}, lots=1)
    assert p.plan() == {"sell_at": 106.0, "sell_why": "target", "protect_at": None, "protect_words": None,
                        "books_half": False}
    bar(p, 100, 107, 99.5, 106.5)
    assert p.reason == "target" and len(p.legs) == 1 and not p.stop_moves


# ---- the moments the dashboard pops up -------------------------------------------------------------------------
def test_each_trade_moment_has_a_lasting_key_in_order():
    _, p = take(sig={"stop_loss": 97.0}, lots=2)      # R = 3
    p.id = 7
    ev = paper.trade_events(p)
    assert [e["type"] for e in ev] == ["open"] and ev[0]["key"] == "7:open"
    o = ev[0]
    assert (o["option"], o["action"], o["underlying"], o["level_name"]) == ("NIFTY24500CE", "BUY CE", "NIFTY", "Opening range")
    assert (o["entry"], o["stop"], o["target"], o["lots"], o["qty"]) == (100.0, 97.0, 106.0, 2, 130)
    assert o["lot_cost"] == 6500 and o["lot_loss"] == pytest.approx(loss_at_stop(100, 97, 65), abs=0.01)
    assert o["stop_pct"] == 3.0 and o["target_pct"] == 6.0 and o["premium"] == pytest.approx(p.fill * 130, abs=0.01)
    bar(p, 100, 103.2, 99.5, 102.5)                   # +1R: half booked, stop to break-even (one moment)
    ev = paper.trade_events(p)
    assert [e["type"] for e in ev] == ["open", "booked"]
    b = ev[1]
    assert (b["lots_sold"], b["lots_left"], b["price"], b["chg_pct"]) == (1, 1, 103.0, 3.0) and b["stop"] == p.be_price
    bar(p, 102.5, 105, 102, 104.8, 2)                 # the stop trails: not a moment of its own
    assert len(paper.trade_events(p)) == 2
    bar(p, 104.8, 104.9, 101, 101.5, 3)
    ev = paper.trade_events(p)
    assert [e["type"] for e in ev] == ["open", "booked", "close"] and ev[-1]["key"] == "7:close"
    c = ev[-1]
    assert c["reason"] == "trailing stop" and c["price"] == 102.0 and c["net"] > 0
    assert c["net"] == pytest.approx(p.net(), abs=0.01)
    q = Position.from_json(p.to_row()["data"])        # read back from the database: the same keys
    q.id = 7
    assert [e["key"] for e in paper.trade_events(q)] == ["7:open", "7:sold0", "7:close"]


def test_the_new_trade_moment_has_the_exact_exit_prices():
    _, p = take(replace(BIG, protect_rupees=500.0, profit_rupees=1000.0), sig={"stop_loss": 90.0}, lots=4)
    p.id = 9
    o = paper.trade_events(p)[0]
    assert {k: o[k] for k in ("sell_at", "sell_why", "protect_at", "protect_words", "books_half")} == p.plan()
    assert o["protect_words"] == "₹500 profit" and o["books_half"] is True and o["sell_why"] == "₹1,000 profit"
    _, q = take(sig={"stop_loss": 97.0}, lots=1)      # the R rules: break-even at +1R, sold at the target
    assert q.plan() == {"sell_at": 106.0, "sell_why": "target", "protect_at": 103.0, "protect_words": "+1R",
                        "books_half": False}


def test_one_lot_trade_announces_the_break_even_move():
    _, p = take(sig={"stop_loss": 97.0}, lots=1)
    p.id = 3
    bar(p, 100, 103.1, 99.5, 102)                     # 1 lot can't be split: only the stop moves
    ev = paper.trade_events(p)
    assert [e["type"] for e in ev] == ["open", "breakeven"] and ev[1]["stop"] == p.be_price
    bar(p, 102, 102.2, 99, 99.5, 2)
    ev = paper.trade_events(p)
    assert [e["type"] for e in ev] == ["open", "breakeven", "close"] and ev[-1]["reason"] == "break-even stop"


def test_stopped_out_trade_is_taken_then_closed():
    _, p = take()
    p.id = 1
    bar(p, 96, 97, 93, 93.5)
    ev = paper.trade_events(p)
    assert [e["type"] for e in ev] == ["open", "close"] and ev[1]["net"] < 0 and ev[1]["chg_pct"] == -6.0


# ---- which alerts it takes -----------------------------------------------------------------------------------
def _closed(d, sym, net_sign):
    _, p = take(sig={"underlying": sym}, lots=1, day=d)
    bar(p, 100, 113, 100, 112) if net_sign > 0 else bar(p, 100, 100, 93, 93)
    return p


@pytest.mark.parametrize("case,code", [
    ("late", "late"), ("move", "level"), ("track", "track"), ("bad_stop", "no_stop"), ("lot_risk", "lot_risk"),
    ("costs", "costs"), ("cash", "cash"), ("open", "max_open"), ("symbol", "symbol"), ("max_trades", "max_trades"),
    ("streak", "streak"), ("daily", "daily_limit"), ("room", "room")])
def test_every_skip_reason(case, code):
    r, sig, at, edge = RULES, dict(SIG), TEN, None
    d = Day(r, "2026-12-10")
    if case == "late":
        at = dtime(14, 31)
    elif case == "move":
        sig["kind"] = "MOVE"
    elif case == "track":
        edge = {"ORB": {"n": 40, "avg_r": -0.12}}
    elif case == "bad_stop":
        sig["stop_loss"] = 100.5
    elif case == "lot_risk":
        sig["stop_loss"] = 80.0                     # 1 lot loses ~₹1,400
    elif case == "costs":
        sig.update(entry=10.0, stop_loss=9.9)
    elif case == "cash":
        d = Day(replace(r, capital=5000), "2026-12-10")
    elif case == "open":
        take(sig={"underlying": "BANKNIFTY"}, lots=1, day=d)
    elif case == "symbol":
        _closed(d, "NIFTY", -1)
    elif case == "max_trades":
        d = Day(replace(r, stop_after_losses=0), "2026-12-10")
        _closed(d, "A", +1), _closed(d, "B", -1)
    elif case == "streak":
        d = Day(replace(r, max_trades=5, daily_max_loss=10000), "2026-12-10")
        _closed(d, "A", -1), _closed(d, "B", -1)
    elif case == "daily":
        d = Day(replace(r, max_trades=9, stop_after_losses=0, daily_max_loss=1000), "2026-12-10")
        _closed(d, "A", -1), _closed(d, "B", -1)
    elif case == "room":
        d = Day(replace(r, max_open=2, daily_max_loss=1200), "2026-12-10")
        take(sig={"underlying": "BANKNIFTY"}, lots=1, day=d)    # ~₹575 at risk while open (with the gap allowance): ~₹625 left
        sig["stop_loss"] = 90.0                                # 1 lot ~₹900 with the allowance: within ₹1,000, not ₹625
    lots, why, got = d.decide(sig, at, edge)
    assert lots == 0 and got == code, why
    assert why and (why[0].isupper() or why[0].isdigit())


def test_a_stop_jumped_by_the_gap_allowance_stays_within_the_limit():
    """The option can open below the stop (a jump between two candles). Sizing leaves room for a jump of 0.25R, so
    that still loses at most the risk per trade; a bigger jump loses more, and the paper test shows it."""
    for entry, stop, lot in ((100.0, 94.0, 65), (47.2, 44.07, 700), (210.0, 150.0, 15), (8.0, 6.5, 1800)):
        r = replace(RULES, risk_per_trade=20000, daily_max_loss=60000, capital=10**7, max_lots=0)
        d, p = take(r, sig={"entry": entry, "stop_loss": stop, "lot_size": lot})
        R = entry - stop
        bar(p, stop - 0.25 * R, stop - 0.2 * R, stop - 0.3 * R, stop - 0.25 * R)
        assert p.reason == "stop-loss (gap)" and -r.risk_per_trade <= p.net() < -0.8 * r.risk_per_trade
    r0 = replace(RULES, gap_allowance_r=0.0)
    d, p = take(r0)                                          # no allowance: the same jump breaks the limit
    bar(p, 92.5, 93.0, 92.0, 92.5)
    assert p.net() < -r0.risk_per_trade


def test_lots_are_capped():
    r = replace(RULES, risk_per_trade=50000, daily_max_loss=150000, capital=10**7)
    lots, why, _ = Day(r, "2026-12-10").decide(SIG, TEN)
    assert lots == 10 and "10-lot cap" in why
    assert Day(replace(r, max_lots=3), "2026-12-10").decide(SIG, TEN)[0] == 3
    assert Day(replace(r, max_lots=0), "2026-12-10").decide(SIG, TEN)[0] > 10           # 0 = no cap


def test_warnings_for_limits_that_cannot_work():
    assert paper.warnings(RULES) == []                                                   # ₹1,000 a trade, ₹3,000 a day
    small = paper.warnings(Rules(capital=10000, risk_per_trade=500, daily_max_loss=200))
    assert any("smaller than your risk per trade" in w for w in small) and any("5%" in w for w in small)
    big = paper.warnings(Rules(capital=10**6, risk_per_trade=10**5, daily_max_loss=10**5))
    assert any("10% of your capital" in w and "41%" in w for w in big) and any("daily loss limit is 10%" in w for w in big)


def test_what_ifs_change_one_rule_then_all():
    codes = [c for c, _, _ in paper.what_ifs(RULES)]
    assert codes == ["now", "move", "cost20", "cost10", "before1", "all"]
    allr = paper.what_ifs(RULES)[-1][2]
    assert "MOVE" in allr.levels and allr.max_cost_r == 0.1 and allr.last_entry == dtime(13, 0)
    done = replace(RULES, levels=paper.ALL_LEVELS, max_cost_r=0.1, last_entry=dtime(12, 0))
    assert [c for c, _, _ in paper.what_ifs(done)] == ["now"]


def test_trade_money_adds_up():
    d, p = take(replace(RULES, risk_per_trade=3000, daily_max_loss=9000))
    bar(p, 100, 107, 99.5, 106.5, 1)                    # +1R: half booked, stop to break-even
    bar(p, 106.5, 109, 105, 105.5, 2)
    v = p.view()
    assert v["premium"] == pytest.approx(p.fill * p.qty, abs=0.01) and v["sold_qty"] == p.qty - p.qty_open
    assert v["gross"] - v["slippage"] - v["charges"] == pytest.approx(v["net"], abs=0.05)
    p.close("2026-12-10T15:10:00+05:30", 104.0, "3:10 PM exit")
    v = p.view()
    assert v["exit_avg"] is not None and v["orders"] == 3
    assert v["gross"] - v["slippage"] - v["charges"] == pytest.approx(v["net"], abs=0.05)


def test_a_stock_trades_again_only_after_its_trade_closes_in_profit():
    r = replace(RULES, max_trades=5, max_open=2)
    d, p = take(r, lots=1, day=Day(r, "2026-12-10"))
    lots, why, code = d.decide(SIG, TEN)
    assert lots == 0 and code == "symbol" and "still open" in why                  # not while it is open
    bar(p, 100, 113, 100, 112)                                                     # target: closed in profit
    assert p.status == "closed" and p.net() > 0
    assert d.decide(SIG, TEN)[0] > 0                                               # a win: NIFTY again
    lost = Day(r, "2026-12-10")
    _closed(lost, "NIFTY", -1)
    lots, why, code = lost.decide(SIG, TEN)
    assert lots == 0 and code == "symbol" and "didn't close in profit" in why
    off = Day(replace(r, again_after_win=False), "2026-12-10")
    _closed(off, "NIFTY", +1)
    assert off.decide(SIG, TEN)[:3:2] == (0, "symbol")                             # rule off: one per symbol
    assert "again once its trade closes in profit" in " ".join(paper.describe(r))
    assert "again" in [c for c, _, _ in paper.what_ifs(replace(r, again_after_win=False))]


def test_a_level_is_judged_only_on_alerts_cheap_enough_to_take():
    a = pd.DataFrame([{"level": "ORB", "entry": 100.0, "stop_loss": 80.0, "lot_size": 50, "r_net": 0.5},   # ~10% of 1R
                      {"level": "ORB", "entry": 100.0, "stop_loss": 99.5, "lot_size": 50, "r_net": -1.5},  # costs > 1R
                      {"level": "PDH", "entry": 100.0, "stop_loss": 80.0, "lot_size": 50, "r_net": -0.2}])
    r = replace(RULES, max_cost_r=0.2)
    assert list(paper.takeable(a, r)) == [True, False, True]
    assert paper.level_edge(a)["ORB"] == {"n": 2, "avg_r": -0.5}                     # every alert
    assert paper.level_edge(a, r)["ORB"] == {"n": 1, "avg_r": 0.5}                   # only the ones it can take
    assert paper.level_edge(a, r)["PDH"]["avg_r"] == -0.2
    assert "cheap enough to take" in " ".join(paper.describe(r))


def test_track_record_needs_enough_alerts_and_takes_winning_levels():
    d = Day(RULES, "2026-12-10")
    assert d.decide(SIG, TEN, {"ORB": {"n": 5, "avg_r": -0.5}})[0] > 0          # too few to judge
    assert d.decide(SIG, TEN, {"ORB": {"n": 50, "avg_r": 0.08}})[0] > 0         # made money: taken
    off = Day(replace(RULES, use_track_record=False), "2026-12-10")
    assert off.decide(SIG, TEN, {"ORB": {"n": 50, "avg_r": -0.3}})[0] > 0


def test_sizing_never_breaks_a_limit():
    rng = random.Random(7)
    for _ in range(3000):
        r = Rules(capital=rng.choice([10000, 50000, 200000]), risk_per_trade=rng.choice([300, 1000, 2500]),
                  daily_max_loss=rng.choice([500, 2000, 6000]), max_open=3, max_trades=5, stop_after_losses=0)
        d = Day(r, "2026-12-10")
        for _k in range(rng.randint(0, 2)):
            e = rng.uniform(20, 300)
            take(r, sig={"underlying": f"X{_k}", "entry": e, "stop_loss": e * 0.97, "lot_size": 15}, lots=1, day=d)
        e = rng.uniform(2, 600)
        s = dict(SIG, entry=e, stop_loss=e * rng.uniform(0.6, 0.99), lot_size=rng.choice([15, 30, 65, 75, 500, 1800]))
        room, cash = d.room(), r.capital - d.cash_in_use()
        lots, why, code = d.decide(s, TEN)
        if lots:
            jumped = s["stop_loss"] - r.gap_allowance_r * (s["entry"] - s["stop_loss"])     # a stop jumped by 0.25R
            loss = loss_at_stop(s["entry"], jumped, lots * s["lot_size"], r.slippage, r.brokerage)
            assert loss <= r.risk_per_trade + 1e-6 and loss <= room + 1e-6, why
            assert lots * s["entry"] * (1 + r.slippage) * s["lot_size"] <= cash + 1e-6
            assert lots <= r.max_lots


def test_daily_loss_never_passes_the_limit_without_gaps():
    """Random days of alerts with continuous option prices (each candle opens at the last close): every trade
    loses at most the risk per trade, and every day at most the daily limit, whatever the stops and trails do."""
    rng = random.Random(11)
    r = Rules(capital=200000, risk_per_trade=800, daily_max_loss=2000, max_trades=6, max_open=3, stop_after_losses=0,
              levels=paper.ALL_LEVELS)
    worst_day = 0.0
    for day_n in range(250):
        alerts, paths = [], {}
        t0 = int(datetime(2026, 1, 1, 9, 30, tzinfo=IST).timestamp()) + day_n * 86400
        for i in range(rng.randint(1, 7)):
            ta = t0 + 300 * rng.randint(0, 50)
            e = rng.uniform(40, 250)
            path, px = [], e
            for k in range(rng.randint(3, 60)):
                o = px
                c = max(0.5, o * (1 + rng.gauss(0, 0.06)))
                path.append([ta + 300 * (k + 1), o, max(o, c) * (1 + rng.uniform(0, 0.03)), min(o, c) * (1 - rng.uniform(0, 0.03)), c])
                px = c
            aid = len(paths)
            paths[aid] = path
            alerts.append({"id": aid, "date": f"D{day_n:03d}", "time": datetime.fromtimestamp(ta, IST).isoformat(),
                           "underlying": f"S{i}", "level": rng.choice(paper.ALL_LEVELS), "action": "BUY CE",
                           "option": f"S{i}CE", "entry": round(e, 2), "stop_loss": round(e * rng.uniform(0.85, 0.97), 2),
                           "lot_size": rng.choice([15, 25, 65]), "r_net": 0.0})
        taken, _ = paper._replay(pd.DataFrame(alerts), paths, r, walk_forward=False)
        for p in taken:
            assert p.status == "closed"
            assert -p.net() <= r.risk_per_trade + 0.01, (p.reason, p.net())
        day = sum(p.net() for p in taken)
        worst_day = min(worst_day, day)
        assert day >= -r.daily_max_loss - 0.01, day
    assert worst_day < -0.5 * r.daily_max_loss          # the test did reach the limit's neighbourhood


# ---- the paper rules on past alerts ----------------------------------------------------------------------
@pytest.fixture
def alert_test_home(home):  # noqa: F811
    from algotrade import backtest_alerts as bt

    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    bt.run(MockGroww(intraday=True), store, cfg, RateLimiter(10**6, 10**7), days=15, stocks=2)
    return cfg, store


def test_alert_test_keeps_option_prices_for_paper(alert_test_home):
    cfg, store = alert_test_home
    tr, pt = store.plan_table("alert_test_trades"), store.plan_table("alert_test_paths")
    priced = tr[tr["priced_with"] == "option prices"]
    assert len(priced) > 20 and set(pt["id"]) == set(priced["id"])
    path = json.loads(pt["path"].iloc[0])
    assert len(path[0]) == 5 and all(a[0] < b[0] for a, b in zip(path, path[1:]))


def test_paper_test_matches_the_alert_test_and_reports_losses(alert_test_home):
    from algotrade import backtest_alerts as bt

    cfg, store = alert_test_home
    out = paper.paper_test(store, cfg)
    assert out["state"] == "done" and [v["code"] for v in out["variants"]] == ["rules", "plain", "every"]
    every = out["variants"][2]
    s = bt.summarise(store.plan_table("alert_test_trades"), cfg)
    assert every["trades"] == s["tested"] and every["net"] == pytest.approx(s["pnl"], abs=1)   # same engine, same costs
    main = out["main"]
    assert main["trades"] + main["skipped"] == out["alerts"]
    assert main["losses"] == sum(1 for t in main["trades_list"] if t["net"] < 0)              # losers are listed
    assert main["largest_loss"] >= -cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100 * 1.5
    assert {x["code"] for x in main["skip_reasons"]} <= set(paper.SKIP_LABELS)


def test_paper_test_is_walk_forward(alert_test_home, monkeypatch):
    cfg, store = alert_test_home
    seen = []
    real = paper.level_edge

    def spy(df, rules=None):
        seen.append(df["date"].max() if len(df) else None)
        return real(df, rules)

    monkeypatch.setattr(paper, "level_edge", spy)
    alerts = paper.priced_alerts(store, cfg)
    paths = {int(i): json.loads(p) for i, p in store.plan_table("alert_test_paths")[["id", "path"]].values}
    days = sorted(alerts["date"].unique())
    seen.clear()
    paper._replay(alerts, paths, paper.rules_from(cfg))
    assert len(seen) == len(days)
    for d, last in zip(days, seen):
        assert last is None or last < d                 # only earlier days


def _store_with_alerts(home, alerts, paths):  # noqa: F811
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    store.save_tables({"alert_test_trades": pd.DataFrame(alerts),
                       "alert_test_paths": pd.DataFrame([{"id": i, "path": json.dumps(p)} for i, p in paths.items()]),
                       "alert_test_meta": pd.DataFrame([{"json": json.dumps({"ran_at": "t1", "from": alerts[0]["date"],
                                                                              "to": alerts[-1]["date"]})}])})
    return cfg, store


def _alert(i, day, hh, mm, entry, stop, exit_, kind="ORB", lot=65):
    t = datetime(2026, 11, day, hh, mm, tzinfo=IST)
    return {"id": i, "date": t.date().isoformat(), "time": t.isoformat(), "underlying": f"S{i}", "level": kind,
            "action": "BUY CE", "option": f"S{i}-CE", "expiry": "2026-11-27", "lot_size": lot, "entry": entry,
            "stop_loss": stop, "target": entry + 2 * (entry - stop), "exit": exit_, "exit_time": None, "result": "x",
            "r_gross": (exit_ - entry) / (entry - stop), "priced_with": "option prices"}


def test_paper_test_shows_trades_over_the_limit_and_what_ifs(home):  # noqa: F811
    """A stop jumped by 1R is shown as a trade over the limit (the verdict must not call the losses small), and
    the what-if table replays one change at a time with each half of the period."""
    alerts, paths = [], {}
    for i, day in enumerate((3, 4, 5, 6, 9, 10)):
        alerts.append(_alert(i, day, 10, 0, 100.0, 90.0, 80.0 if i == 0 else 120.0))
        t = int(datetime(2026, 11, day, 10, 5, tzinfo=IST).timestamp())
        paths[i] = [[t, 99, 101, 97, 98], [t + 300, 80, 82, 79, 80]] if i == 0 else [[t, 100, 121, 99, 120]]
    cfg, store = _store_with_alerts(home, alerts, paths)
    out = paper.paper_test(store, cfg)
    m = out["main"]
    assert out["state"] == "done" and m["trades"] == 6 and m["gap_exits"] == 1
    assert len(m["over_limit"]) == 1 and m["over_limit"][0]["option"] == "S0-CE" and m["over_limit"][0]["net"] < -1000
    assert m["trades_list"][-1]["expiry"] == "2026-11-27" and m["trades_list"][-1]["premium"] > 0
    w = {x["code"]: x for x in out["what_ifs"]}
    assert w["now"]["trades"] == m["trades"] and w["now"]["sum_r"] == pytest.approx(sum(t["r"] for t in m["trades_list"]), abs=0.05)
    assert w["now"]["n_first"] + w["now"]["n_second"] == 6 and out["split_day"] == "2026-11-06"
    assert out["lot_fit"]["alerts"] == 6 and out["warnings"] == []


def test_paper_report_runs_read_only(home, capsys):  # noqa: F811
    from algotrade import paper_report

    alerts = [_alert(i, 3 + i, 10, 0, 100.0, 90.0, 120.0 if i % 2 else 85.0) for i in range(4)]
    paths = {i: [[int(datetime(2026, 11, 3 + i, 10, 5, tzinfo=IST).timestamp()), 100, 121 if i % 2 else 101,
                  99 if i % 2 else 84, 120 if i % 2 else 85]] for i in range(4)}
    cfg, store = _store_with_alerts(home, alerts, paths)
    before = (home / cfg["storage"]["sqlite_path"]).stat().st_mtime
    rep = paper_report.report(store, cfg)
    paper_report._print(rep)
    assert rep["state"] == "done" and len(rep["all_trades"]) == 4 and rep["what_ifs"][0]["code"] == "now"
    assert rep["gaps"]["trades"] == 4 and rep["rupees_10k_rules"]["capital"] == 10000
    assert "What if" in capsys.readouterr().out
    assert (home / cfg["storage"]["sqlite_path"]).stat().st_mtime == before


def test_warns_when_no_ticked_alert_type_can_pass():
    bad = {k: {"n": 400, "avg_r": -0.1} for k in ("ORB", "PDH", "PDL", "RANGE")}
    w = paper.level_warnings(RULES, {**bad, "MOVE": {"n": 389, "avg_r": 0.108}})
    assert len(w) == 1 and w[0].startswith("No alert can be paper traded") and "Fast move (+0.11R)" in w[0]
    assert "isn't ticked" in w[0]
    assert paper.level_warnings(RULES, {**bad, "PDL": {"n": 400, "avg_r": 0.02}}) == []          # one can pass
    assert paper.level_warnings(RULES, {**bad, "PDL": {"n": 5, "avg_r": -0.5}}) == []            # too few to judge
    assert paper.level_warnings(replace(RULES, use_track_record=False), bad) == []
    assert "expect them to lose" in paper.level_warnings(RULES, bad)[0]                         # nothing better to tick
    assert paper.level_warnings(replace(RULES, levels=()), {})[0].startswith("No alert types are ticked")
    fit = {"alerts": 4552, "fit_both": 20, "fit_cash": 963, "fit_risk": 23, "median_lot_cost": 16415, "median_lot_loss": 1964}
    small = paper.level_warnings(replace(RULES, capital=10000, risk_per_trade=1000), {}, fit)
    assert len(small) == 1 and "Only 20 of 4,552 past alerts" in small[0] and "₹16,415" in small[0]


def test_paper_tab_says_why_nothing_is_taken(home):  # noqa: F811
    """The person's case: every ticked level lost money in the alert test and fast moves made money."""
    alerts, paths = [], {}
    for i in range(125):
        kind = ("ORB", "PDH", "PDL", "RANGE", "MOVE")[i % 5]
        win = kind == "MOVE"
        alerts.append(_alert(i, 3 + i % 20, 10, 0, 100.0, 90.0, 115.0 if win else 92.0, kind=kind))
        paths[i] = [[int(datetime(2026, 11, 3 + i % 20, 10, 5, tzinfo=IST).timestamp()), 100, 101, 95, 96]]
    cfg, store = _store_with_alerts(home, alerts, paths)
    v = paper.account_view(store, cfg, now=datetime(2026, 12, 18, 9, 40, tzinfo=IST))
    assert any(w.startswith("No alert can be paper traded") and "Fast move" in w for w in v["warnings"])
    assert v["track"]["ORB"]["skipped"] and not v["track"]["MOVE"]["skipped"] and v["track"]["MOVE"]["avg_r"] > 0
    cfg2 = config.apply_settings(config.load_config(), {"paper_levels": ["ORB", "MOVE"]})
    assert not any(w.startswith("No alert can") for w in paper.account_view(store, cfg2, now=datetime(2026, 12, 18, 9, 40, tzinfo=IST))["warnings"])


def test_paper_test_without_paths_or_alert_test(home):  # noqa: F811
    cfg = config.load_config()
    store = Store(home / cfg["storage"]["sqlite_path"])
    assert paper.paper_test(store, cfg)["state"] == "no_alert_test"
    store.save_tables({"alert_test_trades": pd.DataFrame([{"date": "2026-12-10", "priced_with": "estimate", "r_gross": 1.0,
                                                           "entry": None, "stop_loss": None, "lot_size": 65}]),
                       "alert_test_meta": pd.DataFrame([{"json": json.dumps({"ran_at": "x", "from": "a", "to": "b"})}])})
    assert paper.paper_test(store, cfg)["state"] == "no_paths"


# ---- live paper trading ---------------------------------------------------------------------------------
class FakeFno:
    """Option prices only (get_ltp on FNO, or the option chain); fails the test on anything order-like."""

    def __init__(self, ltp=None, chain=None):
        self.ltp, self.chain, self.calls = dict(ltp or {}), dict(chain or {}), []

    def __getattr__(self, name):
        if "order" in name.lower():
            raise AssertionError(f"paper trading must never call {name}")
        raise AttributeError(name)

    def get_ltp(self, segment, exchange_trading_symbols, timeout=None):
        self.calls.append(("ltp", segment))
        assert segment == "FNO"
        return {k: self.ltp[k.split("_", 1)[1]] for k in exchange_trading_symbols if k.split("_", 1)[1] in self.ltp}

    def get_option_chain(self, exchange, underlying, expiry_date, timeout=None):
        self.calls.append(("chain", underlying))
        return {"underlying_ltp": 1, "strikes": {"24500": {"CE": {"trading_symbol": o, "ltp": v}
                                                           for o, v in self.chain.items()}}}


def _trader(home, g=None, now=None, **paper_cfg):  # noqa: F811
    cfg = config.load_config()
    cfg["paper"] = {**cfg.get("paper", {}), **paper_cfg}
    store = Store(home / cfg["storage"]["sqlite_path"])
    return paper.PaperTrader(store, cfg, g, now=now or _at(datetime(2026, 12, 10).date(), 9, 0)), store, cfg


def _at(day, hh, mm):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=IST)


def test_paper_trader_takes_manages_and_survives_a_restart(home):  # noqa: F811
    day = datetime(2026, 12, 10).date()
    pt, store, cfg = _trader(home)
    p = pt.on_card(dict(SIG, time=T0), expiry="2026-12-15", now=_at(day, 10, 1))
    assert p is not None and p.id and store.paper_rows(statuses=("open",)).shape[0] == 1
    pt.on_price("NIFTY24500CE", 106.5, now=_at(day, 10, 20))
    assert p.be_done and p.stop == p.be_price
    assert pt.on_card(dict(SIG, underlying="BANKNIFTY", trading_symbol="BN1CE"), now=_at(day, 10, 25)) is None
    skip = store.paper_rows(statuses=("skipped",))
    assert "already open" in skip["reason"].iloc[0]
    # restart: the open trade and today's count come back from the database
    pt2, _, _ = _trader(home, now=_at(day, 10, 30))
    assert [x.id for x in pt2.book.open()] == [p.id] and pt2.book.open()[0].be_done
    pt2.on_price("NIFTY24500CE", 112.5, now=_at(day, 10, 40))
    row = store.paper_rows(statuses=("closed",)).iloc[0]
    assert row["reason"] == "target" and row["pnl"] > 0


def test_a_days_moments_come_from_the_database_in_time_order(home):  # noqa: F811
    day = datetime(2026, 12, 10, tzinfo=IST).date()
    pt, store, _ = _trader(home)
    p = pt.on_card(dict(SIG), expiry="2026-12-15", now=_at(day, 10, 1))
    assert pt.on_card(dict(SIG, underlying="BANKNIFTY", trading_symbol="BN1CE"), now=_at(day, 10, 2)) is None   # skipped
    pt.on_price(p.option, 106.5, now=_at(day, 10, 20))
    pt.on_price(p.option, 112.5, now=_at(day, 10, 40))
    ev = paper.events(store, day.isoformat())
    assert ev[0]["type"] == "open" and ev[-1]["type"] == "close" and ev[-1]["reason"] == "target"
    assert all(e["trade_id"] == p.id for e in ev) and len({e["key"] for e in ev}) == len(ev)
    assert [e["time"] for e in ev] == sorted(e["time"] for e in ev)
    assert paper.events(store, "2026-12-11") == []
    assert len(paper.events(store, day.isoformat(), limit=1)) == 1


def test_open_trade_from_an_earlier_day_is_closed_at_its_last_price(home):  # noqa: F811
    day = datetime(2026, 12, 10).date()
    pt, store, _ = _trader(home)
    p = pt.on_card(dict(SIG), now=_at(day, 10, 1))
    pt.on_price(p.option, 98.0, now=_at(day, 11, 0))
    pt.restore(_at(datetime(2026, 12, 11).date(), 9, 0))           # the next morning
    row = store.paper_rows().iloc[0]
    assert row["status"] == "closed" and "last seen price ₹98.00" in row["reason"] and row["pnl"] < 0


def test_poll_prices_from_fno_ltp_then_option_chain_and_square_off(home):  # noqa: F811
    day = datetime(2026, 12, 10).date()
    g = FakeFno(ltp={"NIFTY24500CE": 101.0})
    pt, store, cfg = _trader(home, g)
    p = pt.on_card(dict(SIG), expiry="2026-12-15", now=_at(day, 10, 1))
    assert pt.poll_once(_at(day, 10, 2)) == 1 and p.last_price == 101.0 and g.calls[-1] == ("ltp", "FNO")
    g.ltp.clear()
    g.chain["NIFTY24500CE"] = 102.0                                  # get_ltp misses it: the option chain has it
    assert pt.poll_once(_at(day, 10, 3)) == 1 and p.last_price == 102.0 and ("chain", "NIFTY") in g.calls
    pt._chain_at.clear()
    pt.poll_once(_at(day, 15, 10))                                   # 3:10 PM: sold at the last price
    assert p.status == "closed" and p.reason == "3:10 PM exit" and p.legs[-1]["price"] == 102.0


def test_paper_trading_off_takes_nothing(home):  # noqa: F811
    pt, store, _ = _trader(home, enabled=False)
    assert pt.on_card(dict(SIG), now=_at(datetime(2026, 12, 10).date(), 10, 1)) is None
    assert store.paper_rows().empty


class _Clocks:
    """The wall clock and the monotonic clock: while the computer sleeps, only the wall clock moves."""

    def __init__(self):
        self.wall, self.mono = 1_000_000.0, 500.0

    def run(self, s):
        self.wall, self.mono = self.wall + s, self.mono + s

    def sleep(self, s):
        self.wall += s


def _clocked(home, **paper_cfg):  # noqa: F811
    pt, store, _ = _trader(home, **paper_cfg)
    c = _Clocks()
    pt._wall, pt._mono = (lambda: c.wall), (lambda: c.mono)
    pt.watch_clock()                                                     # the first reading
    return pt, store, c


def test_no_new_paper_trades_right_after_the_computer_wakes(home):  # noqa: F811
    """On 1 Jan 2027 the Mac slept all day with its lid shut, waking for 45 seconds about once an hour. Every paper
    trade opened in one of those wake-ups, on alerts that compared prices across the gap, and nothing watched them."""
    day = datetime(2026, 12, 10, tzinfo=IST).date()
    pt, store, c = _clocked(home)
    c.run(30)
    c.sleep(3600)                                                        # lid shut for an hour
    c.run(5)
    assert pt.on_card(dict(SIG), expiry="2026-12-15", now=_at(day, 12, 54)) is None
    skip = store.paper_rows(statuses=("skipped",)).iloc[0]
    assert "asleep until 12:54 PM" in skip["reason"] and json.loads(skip["data"])["code"] == "asleep"
    assert paper._skip_counts([{"code": "asleep"}])[0]["label"] == paper.SKIP_LABELS["asleep"]
    c.run(14 * 60)
    assert pt.on_card(dict(SIG), expiry="2026-12-15", now=_at(day, 13, 8)) is None        # still waiting
    c.run(2 * 60)
    p = pt.on_card(dict(SIG), expiry="2026-12-15", now=_at(day, 13, 10))                   # 16 minutes awake
    assert p is not None and p.unwatched_min == 0


def test_a_trade_open_while_the_computer_slept_is_marked(home):  # noqa: F811
    day = datetime(2026, 12, 10, tzinfo=IST).date()
    pt, store, c = _clocked(home)
    p = pt.on_card(dict(SIG), expiry="2026-12-15", now=_at(day, 10, 1))
    c.run(60)
    c.sleep(47 * 60)
    c.run(3)
    assert pt.watch_clock(_at(day, 10, 49)) == pytest.approx(47 * 60)
    assert p.unwatched_min == 47.0 and pt.woke_at == _at(day, 10, 49)
    saved = paper.Position.from_json(store.paper_rows(statuses=("open",)).iloc[0]["data"])
    assert saved.unwatched_min == 47.0                                   # kept through a restart
    c.run(10)
    c.sleep(30)                                                          # a short pause isn't sleep
    c.run(1)
    assert pt.watch_clock(_at(day, 10, 50)) == 0 and p.unwatched_min == 47.0
    view = paper.account_view(store, pt.cfg, now=_at(day, 11, 0))
    assert view["day"]["unwatched"] == 1 and view["day"]["open"][0]["unwatched_min"] == 47.0
    assert view["history"]["unwatched"] == 1


def test_collector_offers_every_alert_to_paper_trading(collector):  # noqa: F811
    c, g = collector()
    assert c.paper is not None
    spot = float(g.series["NIFTY"]["close"].iloc[-1])
    _ticks(c, at_open(), _orb_path(spot))
    sig = c.store.query("SELECT * FROM signals")
    rows = c.store.paper_rows()
    assert len(sig) >= 1 and len(rows) == len(sig)          # each alert: a paper trade or the reason it was skipped
    assert set(rows["status"]) <= {"open", "closed", "skipped"} and rows["reason"].notna().all()


def test_no_order_code_anywhere():
    """The project gives guidance and paper trades only: no code calls Groww's order APIs."""
    pat = re.compile(r"\b(place_order|modify_order|cancel_order|place_gtt|smart_order)\b")
    hits = [f"{f}:{i}" for f in list((REPO / "algotrade").glob("*.py")) + list((REPO / "webapp").rglob("*.py"))
            for i, line in enumerate(f.read_text().splitlines(), 1) if pat.search(line)]
    assert hits == []


def test_paper_settings_from_the_dashboard(home):  # noqa: F811
    config.save_settings(paper_levels="orb, move, junk", paper_breakeven_at_r=0, paper_last_entry="13:45",
                         max_trades_per_day=3, paper_max_cost_r=0.15, paper_max_lots=0, paper_gap_allowance_r=0.5)
    r = paper.rules_from(config.apply_settings(config.load_config(), {"paper_stop_after_losses": "x"}))
    assert r.levels == ("ORB", "MOVE") and r.breakeven_at_r == 0 and r.last_entry == dtime(13, 45)
    assert r.max_trades == 3 and r.stop_after_losses == 2          # a bad value is ignored, the default stays
    assert r.max_cost_r == 0.15 and r.max_lots == 0 and r.gap_allowance_r == 0.5
    assert any("Fast move" in x for x in paper.describe(r))


def test_rupee_exits_from_the_settings(home):  # noqa: F811
    config.save_settings(paper_protect_rupees=500, paper_profit_rupees="1000", paper_breakeven_at_r=0)
    r = paper.rules_from(config.load_config())
    assert (r.protect_rupees, r.profit_rupees, r.breakeven_at_r) == (500.0, 1000.0, 0)
    words = " ".join(paper.describe(r))
    assert "₹500 up after slippage and charges" in words and "₹1,000 up after slippage and charges" in words
    assert "so what is left can't turn into a loss" in words
    assert "so the trade can't turn into a loss" in " ".join(paper.describe(replace(r, book_half=False)))
    p = Day(r, "2026-12-10").open_position({**SIG, "stop_loss": 90.0}, 4, T0)
    assert (p.protect_rs, p.profit_rs, p.book_half, p.trail_r) == (500.0, 1000.0, True, 1.0)   # on, though +R is off
    assert paper.warnings(replace(r, protect_rupees=1500.0))[-1].startswith("Trades are sold at ₹1,000 profit")
    plain = {c: x for c, _, x in paper.variants(r)}["plain"]
    assert plain.protect_rupees == plain.profit_rupees == 0             # the comparison without these steps
    assert Position.from_json(p.to_row()["data"]).plan() == p.plan()    # kept with the trade in the database
