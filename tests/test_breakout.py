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
