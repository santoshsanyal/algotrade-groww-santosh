from datetime import datetime, timedelta

import pandas as pd

from algotrade.breakout import BreakoutDetector, make_card, pick_strike
from algotrade.config import load_config
from algotrade.timeutil import IST


def bars(closes, start="2026-12-10 09:15", spread=4.0):
    t0 = pd.Timestamp(start, tz=IST)
    rows = []
    prev = closes[0]
    for i, c in enumerate(closes):
        rows.append(dict(time=t0 + timedelta(minutes=5 * i), open=prev, high=max(prev, c) + spread / 2,
                         low=min(prev, c) - spread / 2, close=c))
        prev = c
    return pd.DataFrame(rows)


def chain(spot):
    rows = []
    for k in range(int(spot) - 200, int(spot) + 201, 50):
        rows.append(dict(strike=k, side="CE", trading_symbol=f"NIFTY{k}CE", ltp=max(5, spot - k + 100),
                         delta=0.5 if abs(k - spot) < 30 else (0.7 if k < spot else 0.3)))
        rows.append(dict(strike=k, side="PE", trading_symbol=f"NIFTY{k}PE", ltp=max(5, k - spot + 100),
                         delta=-0.5 if abs(k - spot) < 30 else (-0.3 if k < spot else -0.7)))
    return pd.DataFrame(rows)


def test_orb_up_breakout_fires_once():
    # 09:15-09:30 range ~ 24490-24512, then quiet, then a strong close above
    closes = [24500, 24505, 24495, 24500, 24502, 24498, 24501, 24540]
    det = BreakoutDetector("NIFTY")
    sig = det.check(bars(closes))
    assert [s.kind for s in sig if s.direction == "UP"][:1] == ["ORB"]
    s = sig[0]
    assert s.stop_underlying < s.level < s.close
    assert det.check(bars(closes + [24550])) == []        # no repeat on the same level


def test_pdl_down_breakout():
    closes = [24500, 24505, 24495, 24500, 24480, 24470, 24440]
    det = BreakoutDetector("NIFTY", prev_day_low=24460)
    kinds = {(s.kind, s.direction) for s in det.check(bars(closes))}
    assert ("PDL", "DOWN") in kinds


def test_no_signal_before_930_or_after_1445():
    det = BreakoutDetector("NIFTY", prev_day_high=24510)
    assert det.check(bars([24500, 24500, 24560], start="2026-12-10 09:05")) == []      # last bar closes 09:20
    late = bars([24500] * 6 + [24600], start="2026-12-10 14:20")
    assert BreakoutDetector("NIFTY", prev_day_high=24510).check(late) == []           # last bar closes 14:55


def test_card_sizing_for_10k():
    cfg = load_config()
    closes = [24500, 24505, 24495, 24500, 24502, 24498, 24501, 24540]
    s = BreakoutDetector("NIFTY").check(bars(closes))[0]
    ch = chain(s.close)
    opt = pick_strike(ch, "CE", s.close)
    assert abs(opt["strike"] - s.close) <= 50
    card = make_card(s, ch, lot_size=65, cfg=cfg)
    assert card.action == "BUY CE" and card.stop_loss < card.entry < card.target
    assert card.target - card.entry == round(2 * (card.entry - card.stop_loss), 2) or abs(
        (card.target - card.entry) - 2 * (card.entry - card.stop_loss)) < 0.02
    budget = cfg["capital"] * cfg["risk"]["risk_per_trade_pct"] / 100
    if card.lots > 1:
        assert (card.entry - card.stop_loss) * 65 * card.lots <= budget + 1e-6
    big = make_card(s, ch, lot_size=500, cfg=cfg)      # never skipped: 1 lot, with a note about the risk
    assert big.status == "TAKE" and big.lots == 1 and "per-trade risk setting" in big.reason


def test_no_opening_range_after_a_late_start():
    """Without the 09:15 candle the 'opening range' would be whatever came first, so it is not used."""
    closes = [24500, 24505, 24495, 24500, 24502, 24498, 24501, 24540]
    late = bars(closes, start="2026-12-10 10:00")
    assert [s for s in BreakoutDetector("NIFTY").check(late) if s.kind == "ORB"] == []


def test_mixed_time_zones_from_database_and_feed():
    """Candles rebuilt from the database carry a fixed +05:30 offset, live ones the Asia/Kolkata zone."""
    from datetime import timezone

    closes = [24500, 24505, 24495, 24500, 24502, 24498, 24501, 24540]
    df = bars(closes)
    fixed = timezone(timedelta(hours=5, minutes=30))
    df["time"] = [t.to_pydatetime().astimezone(fixed) if i < 4 else t.to_pydatetime() for i, t in enumerate(df["time"])]
    sig = BreakoutDetector("NIFTY").check(df)
    assert [s.kind for s in sig if s.direction == "UP"][:1] == ["ORB"]


def test_candle_builder_ignores_late_ticks():
    from algotrade.candles import CandleBuilder

    b = CandleBuilder(5)
    t = datetime(2026, 12, 10, 9, 15, tzinfo=IST)
    b.add(t, 100)
    b.add(t + timedelta(minutes=5), 101)                    # closes the 09:15 candle
    assert b.add(t + timedelta(minutes=2), 50) is None      # a late tick for the closed candle
    assert b.done[0].low == 100 and b.current.low == 101


def _reference_check(det, candles):
    """The original pandas implementation of BreakoutDetector.check, kept to prove the fast one is identical."""
    from algotrade import indicators as ind
    from algotrade.breakout import Breakout, ist_times
    p = det.params
    if len(candles) < 3:
        return []
    df = candles.reset_index(drop=True)
    t = ist_times(df["time"])
    df = df.assign(time=t)
    last_t = t.iloc[-1]
    if not (p.first_signal_after <= (last_t + pd.Timedelta(minutes=5)).time() <= p.no_signal_after):
        return []
    today = df[t.dt.date == last_t.date()]
    a = float(ind.atr(df, p.atr_period).iloc[-1])
    if not a or pd.isna(a):
        return []
    c, prev_c = float(df["close"].iloc[-1]), float(df["close"].iloc[-2])
    buf = p.buffer_atr * a
    out = []

    def up(kind, level):
        if level is not None and c > level + buf and prev_c <= level + buf and det._once(last_t.date(), kind, "UP"):
            out.append(Breakout(last_t.to_pydatetime(), det.underlying, "UP", kind, level, c, a, level - p.stop_atr * a))

    def down(kind, level):
        if level is not None and c < level - buf and prev_c >= level - buf and det._once(last_t.date(), kind, "DOWN"):
            out.append(Breakout(last_t.to_pydatetime(), det.underlying, "DOWN", kind, level, c, a, level + p.stop_atr * a))
    first = today["time"].min()
    orb = ind.opening_range(today, p.orb_minutes) if first.time() <= p.session_open else None
    if orb:
        up("ORB", orb[0])
        down("ORB", orb[1])
    up("PDH", det.prev_day_high)
    down("PDL", det.prev_day_low)
    hist = today.iloc[:-1].tail(p.range_bars)
    if len(hist) == p.range_bars:
        hi, lo = float(hist["high"].max()), float(hist["low"].min())
        if hi - lo <= p.range_max_atr * a:
            up("RANGE", hi)
            down("RANGE", lo)
    return out


def test_fast_check_matches_the_original_exactly():
    import sys
    from pathlib import Path

    import pytest
    sys.path.insert(0, str(Path(__file__).parent))
    from mockgroww import MockGroww
    g = MockGroww(intraday=True)
    n = 0
    for sym in ("NIFTY", "RELIANCE", "MRF"):
        days = sorted({t.date() for t in g.series[sym]["time"]})[-12:]
        for prev, d in zip(days, days[1:]):
            cols = ["time", "open", "high", "low", "close", "volume"]
            day, pv = (pd.DataFrame(g._day_path(sym, x), columns=cols) for x in (d, prev))
            for start in (0, 9):                                       # also a late start (no opening range)
                part = day.iloc[start:].reset_index(drop=True)
                fast = BreakoutDetector(sym, prev_day_high=pv["high"].max(), prev_day_low=pv["low"].min())
                ref = BreakoutDetector(sym, prev_day_high=pv["high"].max(), prev_day_low=pv["low"].min())
                for i in range(1, len(part) + 1):
                    a, b = fast.check(part.iloc[:i]), _reference_check(ref, part.iloc[:i])
                    assert [(x.time, x.kind, x.direction) for x in a] == [(x.time, x.kind, x.direction) for x in b]
                    for x, y in zip(a, b):
                        assert (x.level, x.close, x.atr, x.stop_underlying) == pytest.approx(
                            (y.level, y.close, y.atr, y.stop_underlying), rel=1e-9)
                    n += len(a)
    assert n > 15


# ---- fast moves ----------------------------------------------------------------------------------
def _at(hhmm, day="2026-12-10"):
    return pd.Timestamp(f"{day} {hhmm}", tz=IST).to_pydatetime()


def test_fast_move_steps_once_each_from_0930():
    det = BreakoutDetector("SWIGGY", prev_close=180.0, move_steps=(3.0, 5.0, 7.0))
    assert det.new_move_step(_at("09:20"), 195.0) is None            # before 09:30: never
    assert det.new_move_step(_at("09:30"), 194.4) == ("UP", 7.0)     # a gap already past 7%: one alert, the top step
    assert det.new_move_step(_at("09:31"), 196.0) is None            # no step left above 7%
    assert det.new_move_step(_at("10:00"), 174.0) == ("DOWN", 3.0)   # a fall is tracked on its own
    assert det.new_move_step(_at("14:46"), 160.0) is None            # after 14:45: never
    assert det.new_move_step(_at("09:35", "2026-12-11"), 186.0) == ("UP", 3.0)   # a new day starts afresh


def test_fast_move_needs_previous_close_and_steps():
    assert BreakoutDetector("X", move_steps=(3.0,)).new_move_step(_at("10:00"), 100.0) is None
    assert BreakoutDetector("X", prev_close=90.0).new_move_step(_at("10:00"), 100.0) is None


def test_fast_move_card_and_stop():
    det = BreakoutDetector("NIFTY", prev_close=24000.0, move_steps=(1.0, 2.0))
    df = bars([24100 + 30 * i for i in range(12)])
    t = _at("10:12")
    hit = det.new_move_step(t, 24300.0)
    assert hit == ("UP", 1.0)
    b = det.move_breakout(t, 24300.0, *hit, df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy())
    assert b.kind == "MOVE" and b.direction == "UP" and round(b.pct, 2) == 1.25 and b.ref == 24000.0
    assert b.level == 24000.0 * 1.01
    assert b.close - 2 * b.atr - 1e-9 <= b.stop_underlying <= b.close - 0.5 * b.atr + 1e-9   # 0.5 to 2 ATRs away
    card = make_card(b, chain(24300.0), 75, load_config())
    assert card.kind == "MOVE" and card.action == "BUY CE" and card.level == round(24240.0, 2)
    assert card.stop_loss < card.entry < card.target
    assert card.reason.startswith("Fast move: NIFTY is up 1.2% today")


def test_fast_move_down_stop_above_price():
    det = BreakoutDetector("TCS", prev_close=3000.0, move_steps=(3.0,))
    df = bars([2950 - 10 * i for i in range(10)], spread=6.0)
    t = _at("11:00")
    hit = det.new_move_step(t, 2900.0)
    b = det.move_breakout(t, 2900.0, *hit, df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy())
    assert hit == ("DOWN", 3.0) and b.stop_underlying > 2900.0
    assert make_card(b, chain(2900.0), 175, load_config()).action == "BUY PE"


def test_remember_stops_repeats_after_restart():
    det = BreakoutDetector("SBIN", prev_close=800.0, move_steps=(3.0, 5.0))
    det.remember(_at("10:00").date(), "MOVE", "UP", 824.0)            # the 3% alert given before the restart
    assert det.new_move_step(_at("10:05"), 826.0) is None
    assert det.new_move_step(_at("10:06"), 841.0) == ("UP", 5.0)
    det.remember(_at("10:00").date(), "ORB", "UP", 805.0)
    assert det._fired[(_at("10:00").date(), "ORB", "UP")] is True


def test_check_move_arrays_on_closed_candles():
    det = BreakoutDetector("RELIANCE", prev_close=1000.0, move_steps=(3.0,))
    df = bars([1000 + 3 * i for i in range(20)])                     # +3% reached at the 11th candle's close
    times = pd.DatetimeIndex(df["time"])
    h, lo, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    out = []
    for i in range(1, len(df) + 1):
        out += det.check_move_arrays(times[:i], h[:i], lo[:i], c[:i])
    assert len(out) == 1 and out[0].kind == "MOVE" and out[0].close >= 1030.0
    assert out[0].time == times[10].to_pydatetime()                  # stamped with that candle (like breakouts)
