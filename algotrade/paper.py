"""🧾 Paper trading: practice trades on the live alerts, with strict risk limits.

NOTHING HERE PLACES ORDERS. No function in this file (or anywhere in this project) calls Groww's order APIs.
A paper trade is a row in the local database; its "fills" are live option prices, with slippage and charges
taken off, so the result is close to what the same trade would have made.

No set of rules can promise zero losses. These rules decide how much a single trade and a single day are
allowed to lose, and they keep to it:

1. Which alerts it takes: only the levels you allow (fast moves are left out by default), and once the alert
   test has a track record, not a level whose past alerts lost money after costs. No new trades after 2:30 PM,
   one trade per symbol a day.
2. How much it risks: a trade is sized so that its stop-loss, with slippage and charges, costs at most your
   risk per trade. If even one lot would cost more, the alert is skipped (live alert cards still show 1 lot).
   It never risks more than what is left of today's loss limit, counting every open trade as if its stop were
   hit, and never spends more cash than your capital. After N losing trades in a row, or once the daily loss
   limit is used up, it stops for the day (the kill switch).
3. How it manages a trade: the stop-loss is always there. At +1R (or, when set, once the trade is a set number
   of rupees up after slippage and charges) it books half the lots (when there are 2 or more) and moves the stop
   to break-even (entry plus charges), so the rest can't lose unless the price jumps past the stop. Then the stop
   follows the best price 1R behind it. The rest is sold at the target (or, when set, once the whole trade is a
   set number of rupees up after costs), or at 3:10 PM. Those rupee levels are exact prices on the 0.05 tick,
   worked out with the same slippage and charges as the trade's result.

The same rules replay past alerts (paper_test): the alert test's real option prices, walk-forward (a level is
judged only on alerts from earlier days), with slippage and charges, losing trades included.

Run:  python -m algotrade.paper            (the paper rules on the last alert test, in the terminal)
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time as _clock
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, time, timedelta

import pandas as pd

from .risk import (
    SLIPPAGE_MIN_TICKS,
    STOP_SLIP_PCT,
    TICK,
    charges,
    slippage_for,
    stop_sell_price,
)
from .timeutil import IST, is_market_open, now_ist, parse_hhmm

log = logging.getLogger("algotrade.paper")

LEVEL_NAMES = {"ORB": "Opening range", "PDH": "Yesterday's high", "PDL": "Yesterday's low",
               "RANGE": "Tight 1-hour range", "MOVE": "Fast move"}
ALL_LEVELS = tuple(LEVEL_NAMES)
DEFAULTS = {"enabled": True, "levels": ["ORB", "PDH", "PDL", "RANGE"], "use_track_record": True,
            "min_track_alerts": 20, "last_entry": "14:30", "one_per_symbol": True, "again_after_win": True,
            "stop_after_losses": 2,
            "max_cost_r": 0.5, "breakeven_at_r": 1.0, "book_half": True, "trail_r": 1.0, "target_r": 2.0,
            "protect_rupees": 0, "profit_rupees": 0, "max_lots": 10, "gap_allowance_r": 0.25, "poll_seconds": 3}


def rupee(v: float) -> str:
    return ("−₹" if v < -0.5 else "₹") + f"{abs(v):,.0f}"


def exit_label(t: time) -> str:
    """'3:10 PM exit' (the same words as the alert test)."""
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'PM' if t.hour >= 12 else 'AM'} exit"


SLEEP_MIN_S = 60     # the wall clock ran this much further than the monotonic clock: the computer slept
WAKE_WAIT_MIN = 15   # after a sleep, new paper trades wait this long: an alert right after waking can compare prices
                     # across the gap, and a trade needs its stop-loss and target watched from the start


# ---- rules ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Rules:
    capital: float = 100000.0
    risk_per_trade: float = 1000.0         # ₹: a trade's stop-loss may cost at most this (slippage, charges in)
    daily_max_loss: float = 3000.0         # ₹: the day's losses, open trades counted at their stop, stay within
    max_trades: int = 2
    max_open: int = 1
    stop_after_losses: int = 2             # losing trades in a row that end the day (0 = off)
    levels: tuple = ("ORB", "PDH", "PDL", "RANGE")
    use_track_record: bool = True
    min_track_alerts: int = 20
    last_entry: time = time(14, 30)
    exit_by: time = time(15, 10)
    one_per_symbol: bool = True
    again_after_win: bool = True           # with one_per_symbol: a symbol may trade again once its trades today closed in profit
    max_cost_r: float = 0.5                # skip when charges + slippage eat more than this share of 1R
    max_lots: int = 10                     # lots a trade at most (0 = no cap): big sizes don't fill at the alert price
    gap_allowance_r: float = 0.25          # size for a stop that fills this many R lower (the price jumps past it)
    breakeven_at_r: float = 1.0            # 0 = off (then no half booking and no trailing either)
    book_half: bool = True
    trail_r: float = 1.0                   # 0 = off
    target_r: float = 2.0
    protect_rupees: float = 0.0            # ₹ up after costs that books half and moves the stop to break-even (0 = at +breakeven_at_r R)
    profit_rupees: float = 0.0             # ₹ up after costs that sells everything (0 = off: the R target only)
    slippage: float = 0.005                # fraction of the premium, each side
    brokerage: float = 20.0                # ₹ per order
    slippage_floor_ticks: float = 0.0      # slippage is at least this many 0.05 ticks a side (1: a ₹2 option pays 2.5%)
    stop_slip: float = 0.0                 # replays on candles: a stop hit inside a candle sells this share below it
    limits: bool = True                    # False: take every alert at 1+ lot (the "every alert" comparison)
    enabled: bool = True
    poll_seconds: float = 3.0

    def slip_for(self, entry: float) -> float:
        """Slippage for an option at `entry`: the share of the premium, or the tick floor if that is bigger."""
        return slippage_for(entry, self.slippage, self.slippage_floor_ticks)


def paper_settings(cfg: dict) -> dict:
    return {**DEFAULTS, **((cfg or {}).get("paper") or {})}


def rules_from(cfg: dict) -> Rules:
    p = paper_settings(cfg)
    r = cfg.get("risk") or {}
    cap = float(cfg.get("capital", 100000))
    at = cfg.get("alert_test") or {}
    levels = tuple(k for k in (p.get("levels") or []) if k in LEVEL_NAMES)
    return Rules(
        capital=cap, risk_per_trade=cap * float(r.get("risk_per_trade_pct", 1.0)) / 100,
        daily_max_loss=cap * float(r.get("daily_max_loss_pct", 3.0)) / 100,
        max_trades=max(1, int(r.get("max_trades_per_day", 2))), max_open=max(1, int(r.get("max_open_positions", 1))),
        stop_after_losses=max(0, int(p["stop_after_losses"])), levels=levels,
        use_track_record=bool(p["use_track_record"]), min_track_alerts=max(1, int(p["min_track_alerts"])),
        last_entry=parse_hhmm(str(p["last_entry"])),
        exit_by=parse_hhmm((cfg.get("session") or {}).get("square_off_by", "15:10")),
        one_per_symbol=bool(p["one_per_symbol"]), again_after_win=bool(p["again_after_win"]),
        max_cost_r=float(p["max_cost_r"]),
        max_lots=max(0, int(p["max_lots"])), gap_allowance_r=max(0.0, float(p["gap_allowance_r"])),
        breakeven_at_r=max(0.0, float(p["breakeven_at_r"])), book_half=bool(p["book_half"]),
        trail_r=max(0.0, float(p["trail_r"])), target_r=max(0.5, float(p["target_r"])),
        protect_rupees=max(0.0, float(p["protect_rupees"])), profit_rupees=max(0.0, float(p["profit_rupees"])),
        slippage=float(p.get("slippage_pct", at.get("slippage_pct", 0.5))) / 100,
        brokerage=float(p.get("brokerage_per_order", at.get("brokerage_per_order", 20))),
        slippage_floor_ticks=max(0.0, float(p.get("slippage_min_ticks", at.get("slippage_min_ticks", SLIPPAGE_MIN_TICKS)))),
        stop_slip=max(0.0, float(p.get("stop_slip_pct", at.get("stop_slip_pct", STOP_SLIP_PCT)))) / 100,
        enabled=bool(p["enabled"]), poll_seconds=max(1.0, float(p["poll_seconds"])))


def warnings(r: Rules) -> list[str]:
    """Settings that make the paper rules unworkable or reckless, in plain words (empty list: fine)."""
    out = []
    cap = r.capital or 0
    if r.daily_max_loss < r.risk_per_trade:
        out.append(f"Your daily loss limit ({rupee(r.daily_max_loss)}) is smaller than your risk per trade "
                   f"({rupee(r.risk_per_trade)}), so every trade is cut down to {rupee(r.daily_max_loss)} or skipped. "
                   "Set the daily limit to 2–3 times the risk per trade (Settings).")
    pct = 100 * r.risk_per_trade / cap if cap else 0
    if pct > 2.0 + 1e-9:
        five = 100 * (1 - (1 - pct / 100) ** 5)
        out.append(f"You risk {pct:g}% of your capital on each trade: 5 losing trades in a row (it happens often) would "
                   f"lose about {five:.0f}% of it. Most traders risk 1–2% a trade.")
    dpct = 100 * r.daily_max_loss / cap if cap else 0
    if dpct > 6.0 + 1e-9:
        out.append(f"Your daily loss limit is {dpct:g}% of your capital: three bad days would lose about "
                   f"{100 * (1 - (1 - dpct / 100) ** 3):.0f}%. A daily limit of 2–5% is common.")
    if 0 < r.profit_rupees <= r.protect_rupees:
        out.append(f"Trades are sold at {rupee(r.profit_rupees)} profit before they reach the {rupee(r.protect_rupees)} that "
                   "moves the stop to break-even, so that step never happens. Set break-even at a smaller profit.")
    return out


def level_warnings(r: Rules, edge: dict, fit: dict | None = None) -> list[str]:
    """When the alert test's record or the lot sizes leave nothing (or almost nothing) to paper trade."""
    out = []
    if not r.levels:
        out.append("No alert types are ticked in the paper rules, so no alert is taken. Tick at least one.")
    elif r.use_track_record:
        def judged(k):
            e = edge.get(k)
            return e if e and e["n"] >= r.min_track_alerts else None
        blocked = [k for k in r.levels if judged(k) and judged(k)["avg_r"] <= 0]
        if len(blocked) == len(r.levels):
            lost = ", ".join(f"{LEVEL_NAMES.get(k, k)} {edge[k]['avg_r']:+.2f}R" for k in blocked)
            msg = (f"No alert can be paper traded with these rules. Every alert type you ticked lost money after costs in "
                   f"the alert test ({lost} per alert), and \"Skip levels that lost money\" is on.")
            good = [k for k in ALL_LEVELS if k not in r.levels and judged(k) and judged(k)["avg_r"] > 0]
            if good:
                made = ", ".join(f"{LEVEL_NAMES.get(k, k)} ({edge[k]['avg_r']:+.2f}R)" for k in good)
                msg += (f" {made} made money and isn't ticked: tick it in the paper rules, or untick that box to watch "
                        "trades on the others (expect them to lose).")
            else:
                msg += " Untick that box to watch trades anyway, but expect them to lose."
            out.append(msg)
    f = fit or {}
    if f.get("alerts") and f["fit_both"] < 0.25 * f["alerts"]:
        out.append(f"Only {f['fit_both']:,} of {f['alerts']:,} past alerts ({100 * f['fit_both'] / f['alerts']:.0f}%) fit 1 lot "
                   f"at your limits. A typical lot cost {rupee(f['median_lot_cost'])} (your capital: {rupee(r.capital)}) "
                   f"and lost {rupee(f['median_lot_loss'])} at its stop-loss (your risk per trade: {rupee(r.risk_per_trade)}), "
                   "so most alerts are skipped for size.")
    return out


def describe(r: Rules) -> list[str]:
    """The rules in plain words (dashboard and CLI)."""
    lv = ", ".join(LEVEL_NAMES[k] for k in r.levels) or "none"
    out = [f"Takes only these alerts: {lv}." + ("" if "MOVE" in r.levels else " Fast moves are left out: buying after a big move is riskier."),
           (f"Skips a level whose past alerts lost money after costs in the alert test, counting only the alerts cheap "
            f"enough to take (judged once it has {r.min_track_alerts}+ of them)." if r.use_track_record
            else "Doesn't look at the alert test's track record."),
           f"Every trade has a stop-loss. It is sized so the stop-loss costs at most {rupee(r.risk_per_trade)} with "
           f"slippage and charges" + (f", even if the price jumps {r.gap_allowance_r:g}R past the stop before it sells"
                                      if r.gap_allowance_r > 0 else "")
           + "; if 1 lot would cost more, the alert is skipped." + (f" At most {r.max_lots} lot{'s' if r.max_lots != 1 else ''} a trade."
                                                                    if r.max_lots else ""),
           f"Daily loss limit {rupee(r.daily_max_loss)}: a new trade must fit in what is left, counting open trades at "
           f"their stop-loss. Once it is used up, no more trades that day.",
           f"At most {r.max_trades} trade{'s' if r.max_trades != 1 else ''} a day and {r.max_open} open at a time"
           + ((", one per symbol" + (" (again once its trade closes in profit)" if r.again_after_win else ""))
              if r.one_per_symbol else "") + "."
           + (f" Stops for the day after {r.stop_after_losses} losing trade{'s' if r.stop_after_losses != 1 else ''} in a row." if r.stop_after_losses else ""),
           f"Skips a trade when charges and slippage would eat more than {r.max_cost_r:.0%} of 1R.",
           f"Never spends more than your {rupee(r.capital)} capital on option premiums."]
    if r.protect_rupees > 0 or r.breakeven_at_r > 0:
        at = (f"Once a trade is {rupee(r.protect_rupees)} up after slippage and charges" if r.protect_rupees > 0
              else f"At +{r.breakeven_at_r:g}R")
        out.append(at + ": " + ("books half the lots (with 2 or more) and " if r.book_half else "")
                   + "moves the stop to break-even (entry plus charges), so " + ("what is left" if r.book_half else "the trade")
                   + " can't turn into a loss unless the price jumps past it"
                   + (f"; then trails it {r.trail_r:g}R behind the best price." if r.trail_r > 0 else "."))
    sell = (f"Sells what is left once the whole trade is {rupee(r.profit_rupees)} up after slippage and charges (or at "
            f"+{r.target_r:g}R, the target, if that comes first)" if r.profit_rupees > 0
            else f"Sells the rest at +{r.target_r:g}R (the target)")
    out.append(f"{sell}, or at {exit_label(r.exit_by)[:-5]}. No new trades after {exit_label(r.last_entry)[:-5]}.")
    tick = (f" (at least {r.slippage_floor_ticks:g} tick{'s' if r.slippage_floor_ticks != 1 else ''} of ₹{TICK:g})"
            if r.slippage_floor_ticks > 0 else "")
    out.append(f"Costs: {r.slippage * 100:.1f}% slippage each way{tick}, ₹{r.brokerage:g} per order, STT, exchange "
               "charges, stamp duty and GST.")
    return out


# ---- one paper trade --------------------------------------------------------------------------------------
@dataclass
class Position:
    underlying: str
    kind: str
    action: str
    option: str
    lot_size: int
    lots: int
    entry: float                     # the option's price when the alert fired
    stop0: float                     # the alert's stop-loss (premium)
    target: float
    opened_at: str                   # ISO time the trade was taken
    day: str = ""
    exchange: str = "NSE"
    expiry: str | None = None
    slippage: float = 0.005
    brokerage: float = 20.0
    be_at_r: float = 1.0
    book_half: bool = True
    trail_r: float = 1.0
    protect_rs: float = 0.0          # ₹ up after costs that books half and moves the stop to break-even (0: +be_at_r R)
    profit_rs: float = 0.0           # ₹ up after costs that sells everything (0: the target only)
    stop_slip: float = 0.0           # replays on candles: a stop hit inside a candle sells this share below it
    note: str = ""                   # why it was taken (sizing)
    id: int | None = None
    status: str = "open"
    reason: str = ""                 # how it ended
    qty_open: int = -1
    stop: float = 0.0
    peak: float = 0.0
    be_done: bool = False
    legs: list = field(default_factory=list)        # sales: {"time", "qty", "price", "why"}
    stop_moves: list = field(default_factory=list)  # {"time", "stop", "why"}
    closed_at: str | None = None
    last_price: float | None = None
    last_time: str | None = None
    unwatched_min: float = 0.0       # minutes it was open while the computer slept: no stop-loss or target watched

    def __post_init__(self):
        if self.qty_open < 0:
            self.qty_open = self.qty
        self.stop = self.stop or self.stop0
        self.peak = self.peak or self.entry
        self.day = self.day or str(self.opened_at)[:10]

    # -- numbers --
    @property
    def qty(self) -> int:
        return int(self.lots) * int(self.lot_size)

    @property
    def r_unit(self) -> float:
        return self.entry - self.stop0

    @property
    def fill(self) -> float:
        return self.entry * (1 + self.slippage)

    @property
    def be_price(self) -> float:
        """The price at which selling everything gets the entry and both sides' charges back."""
        q = self.qty
        if q <= 0:
            return self.entry
        c = charges(self.fill * q, self.fill * q, 2, self.brokerage)
        return round(math.ceil(((self.fill * q + c) / (q * (1 - self.slippage))) / TICK - 1e-6) * TICK, 2)

    def _sold(self) -> tuple[float, int]:
        return sum(lg["qty"] * lg["price"] * (1 - self.slippage) for lg in self.legs), len(self.legs)

    def net(self, mark: float | None = None) -> float:
        """Rupees after slippage and charges. The open quantity is valued as if sold at `mark` now (default: the
        last price)."""
        sold, n = self._sold()
        orders = 1 + n
        if self.qty_open:
            px = mark if mark is not None else (self.last_price if self.last_price is not None else self.entry)
            sold += self.qty_open * px * (1 - self.slippage)
            orders += 1
        buy = self.fill * self.qty
        return sold - buy - charges(buy, sold, orders, self.brokerage)

    def worst_case(self) -> float:
        """Net rupees if the open quantity were stopped out now (gaps aside)."""
        return self.net(mark=self.stop) if self.status == "open" else self.net()

    @property
    def risk_rupees(self) -> float:
        """The planned loss at the first stop-loss, with slippage and charges (1R in rupees)."""
        return loss_at_stop(self.entry, self.stop0, self.qty, self.slippage, self.brokerage)

    def r_mult(self, mark: float | None = None) -> float:
        rr = self.risk_rupees
        return self.net(mark) / rr if rr > 0 else 0.0

    # -- exact exit prices --
    def price_for_net(self, rupees: float) -> float | None:
        """The lowest price on the 0.05 tick at which selling what is still open leaves the whole trade at least
        `rupees` up after slippage and charges (lots already sold counted). None when nothing is open."""
        if self.qty_open <= 0:
            return None
        base = self.net(mark=0.0)
        per_rupee = self.net(mark=1.0) - base            # net is a straight line in the price: charges are percentages
        if per_rupee <= 0:
            return None
        px = round(max(TICK, math.ceil((rupees - base) / per_rupee / TICK - 1e-6) * TICK), 2)
        while self.net(mark=px) < rupees - 1e-6:          # never a tick too low ...
            px = round(px + TICK, 2)
        while px > TICK and self.net(mark=round(px - TICK, 2)) >= rupees - 1e-6:     # ... nor a tick too high
            px = round(px - TICK, 2)
        return px

    def be_trigger(self) -> float | None:
        """The price that books half and moves the stop to break-even: where the trade is `protect_rs` rupees up
        after costs, or else +be_at_r R. None when that step is off."""
        if self.protect_rs > 0:
            return self.price_for_net(self.protect_rs)
        if self.be_at_r > 0 and self.r_unit > 0:
            return self.entry + self.be_at_r * self.r_unit
        return None

    def be_words(self) -> str:
        return f"{rupee(self.protect_rs)} profit" if self.protect_rs > 0 else f"+{self.be_at_r:g}R"

    def exit_target(self) -> tuple[float, str]:
        """Where what is still open is sold for profit, and why: the price that leaves the whole trade `profit_rs`
        rupees up after costs, when that comes before the target, or else the target."""
        if self.profit_rs > 0:
            px = self.price_for_net(self.profit_rs)
            if px is not None and px < self.target:
                return px, f"{rupee(self.profit_rs)} profit"
        return self.target, "target"

    def plan(self) -> dict:
        """The exits as planned when the trade was taken, as exact prices: where the stop moves to break-even (and
        half is booked), and where it is sold for profit."""
        f = replace(self, legs=[], stop_moves=[], qty_open=self.qty, status="open", be_done=False, stop=self.stop0,
                    peak=self.entry)
        sell_at, sell_why = f.exit_target()
        trig = f.be_trigger()
        on = trig is not None and f.r_unit > 0 and trig < sell_at
        return {"sell_at": round(sell_at, 2), "sell_why": sell_why, "protect_at": round(trig, 2) if on else None,
                "protect_words": f.be_words() if on else None, "books_half": bool(on and self.book_half and self.lots >= 2)}

    # -- events --
    def _leg(self, t: str, q: int, price: float, why: str) -> None:
        q = min(q, self.qty_open)
        if q <= 0:
            return
        self.legs.append({"time": t, "qty": int(q), "price": round(float(price), 2), "why": why})
        self.qty_open -= q
        if self.qty_open == 0:
            self.status, self.reason, self.closed_at = "closed", why, t

    def _move_stop(self, t: str, stop: float, why: str) -> None:
        stop = round(stop, 2)
        if stop > self.stop + 1e-9:
            self.stop = stop
            self.stop_moves.append({"time": t, "stop": stop, "why": why})

    def stop_kind(self) -> str:
        if self.stop <= self.stop0 + 1e-9:
            return "stop-loss"
        return "break-even stop" if self.stop <= self.be_price + TICK + 1e-9 else "trailing stop"

    def close(self, t: str, price: float, why: str) -> None:
        if self.status == "open":
            self._leg(t, self.qty_open, price, why)

    def _stop_fill(self, low: float) -> float:
        """Where a stop hit inside a candle sells (replays only: live prices are sold where they are seen)."""
        return stop_sell_price(self.stop, self.stop_slip, low) if self.stop_slip > 0 else self.stop

    def step(self, t: str, o: float, h: float, lo: float, c: float, tick: bool = False) -> None:
        """One price update: a 5-minute option candle (backtest) or a live price (tick=True, o=h=l=c). Cautious
        where a candle can't tell the order: a stop touched in the same candle as the target counts first, and a
        jump past the target books only the target. A stop raised during a candle (at +1R, or trailing its high)
        is hit in that candle only if the candle closed below it (the close comes after the high). Profit levels
        in rupees are exact prices (exit_target, be_trigger), checked the same way as the target and +1R."""
        if self.status != "open":
            return
        o, h, lo, c = (float(x) for x in (o, h, lo, c))
        self.last_price, self.last_time = c, t
        if o <= self.stop:
            return self.close(t, o, self.stop_kind() + ("" if tick else " (gap)"))
        tgt, why = self.exit_target()
        if o >= tgt:
            return self.close(t, tgt, why)
        if lo <= self.stop:
            return self.close(t, self._stop_fill(lo), self.stop_kind())
        before = self.stop
        R = self.r_unit
        trigger = None if self.be_done else self.be_trigger()
        if trigger is not None and R > 0 and trigger < tgt and h >= trigger:
            if self.book_half and self.lots >= 2 and self.qty_open == self.qty:
                half = self.lots // 2
                self._leg(t, half * self.lot_size, c if tick else trigger,
                          f"booked {half} of {self.lots} lots at {self.be_words()}")
            self.be_done = True
            self._move_stop(t, min(self.be_price, trigger - TICK), "break-even")
            tgt, why = self.exit_target()             # what is left now has its own price for the profit
        if h >= tgt:
            return self.close(t, tgt, why)
        self.peak = max(self.peak, h)
        if self.be_done and self.trail_r > 0:
            self._move_stop(t, self.peak - self.trail_r * R, "trailing")
        if self.stop > before and c <= self.stop:
            # the stop was raised when the candle reached its high, and the candle closed below it afterwards:
            # the price crossed the new stop after it was set, so it was hit there
            return self.close(t, self._stop_fill(lo), self.stop_kind())

    # -- storage --
    def to_row(self) -> dict:
        return {"day": self.day, "time": self.opened_at, "underlying": self.underlying, "kind": self.kind,
                "action": self.action, "option": self.option, "status": self.status, "reason": self.reason,
                "pnl": round(self.net(), 2) if self.status == "closed" else None,
                "data": json.dumps(asdict(self), default=str)}

    @classmethod
    def from_json(cls, data: str) -> "Position":
        d = json.loads(data)
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

    def money(self) -> dict:
        """Where the rupees went: premium paid, sales, slippage, charges, before and after costs."""
        q = self.qty
        mark = self.last_price if self.last_price is not None else self.entry
        sold_q = sum(lg["qty"] for lg in self.legs)
        sold_px = sum(lg["qty"] * lg["price"] for lg in self.legs)
        value = sold_px + self.qty_open * mark                     # at market prices, before slippage
        buy, sold = self.fill * q, value * (1 - self.slippage)
        orders = 1 + len(self.legs) + (1 if self.qty_open else 0)
        return {"premium": round(buy, 2), "premium_at_alert_price": round(self.entry * q, 2),
                "exit_avg": round(sold_px / sold_q, 2) if sold_q else None, "sold_qty": int(sold_q),
                "gross": round(value - self.entry * q, 2),
                "slippage": round(self.entry * q * self.slippage + value * self.slippage, 2),
                "charges": round(charges(buy, sold, orders, self.brokerage), 2), "orders": orders}

    def view(self) -> dict:
        """What the dashboard shows for a trade."""
        d = asdict(self)
        plan = self.plan()
        if self.status == "open":                      # after half is booked, the rest has its own profit price
            at, why = self.exit_target()
            plan.update(sell_at=round(at, 2), sell_why=why)
        d.update(plan)
        d.update(qty=self.qty, fill=round(self.fill, 2), r_unit=round(self.r_unit, 2), be_price=round(self.be_price, 2),
                 risk_rupees=round(self.risk_rupees, 2), net=round(self.net(), 2), r=round(self.r_mult(), 2),
                 lot_cost=round(self.entry * self.lot_size, 2),
                 lot_loss=round(loss_at_stop(self.entry, self.stop0, self.lot_size, self.slippage, self.brokerage), 2),
                 worst_case=round(self.worst_case(), 2), stop_kind=self.stop_kind(),
                 level_name=LEVEL_NAMES.get(self.kind, self.kind),
                 stop_pct=round(100 * self.r_unit / self.entry, 1) if self.entry else None, **self.money())
        return d


def loss_at_stop(entry: float, stop: float, qty: int, slippage: float = 0.005, brokerage: float = 20.0) -> float:
    """What a trade of `qty` loses if it is stopped out at `stop`: price, slippage both ways and charges."""
    buy, sell = entry * (1 + slippage) * qty, stop * (1 - slippage) * qty
    return max(0.0, buy - sell) + charges(buy, sell, 2, brokerage)


# ---- one day: the limits ----------------------------------------------------------------------------------
class Day:
    """The trades taken on one day and the checks a new alert has to pass."""

    def __init__(self, rules: Rules, day: str, taken: list[Position] | None = None):
        self.rules, self.day = rules, day
        self.taken: list[Position] = list(taken or [])

    def open(self) -> list[Position]:
        return [p for p in self.taken if p.status == "open"]

    def realised(self) -> float:
        return sum(p.net() for p in self.taken if p.status == "closed")

    def worst_case(self) -> float:
        """Today's result if every open trade were stopped out now: never better than the closed trades alone."""
        return self.realised() + sum(min(0.0, p.worst_case()) for p in self.open())

    def loss_streak(self) -> int:
        n = 0
        for p in sorted((p for p in self.taken if p.status == "closed"), key=lambda p: str(p.closed_at), reverse=True):
            if p.net() >= 0:
                break
            n += 1
        return n

    def cash_in_use(self) -> float:
        return sum(p.fill * p.qty_open for p in self.open())

    def at_risk(self) -> float:
        """Today's result if every open trade sold at its stop minus the gap allowance (never better than the
        closed trades alone): what the daily limit counts."""
        g = self.rules.gap_allowance_r
        return self.realised() + sum(min(0.0, p.net(mark=max(0.0, p.stop - g * p.r_unit))) for p in self.open())

    def room(self) -> float:
        return max(0.0, self.rules.daily_max_loss + min(0.0, self.at_risk()))

    def stopped(self) -> str | None:
        """Why no more trades will be taken today (the kill switch), or None."""
        r = self.rules
        if not r.limits:
            return None
        if self.realised() <= -r.daily_max_loss + 0.5:
            return f"Daily loss limit reached ({rupee(self.realised())} of {rupee(-r.daily_max_loss)}). No more trades today."
        if r.stop_after_losses and self.loss_streak() >= r.stop_after_losses:
            return f"{self.loss_streak()} losing trades in a row. No more trades today."
        if len(self.taken) >= r.max_trades:
            return f"{len(self.taken)} of {r.max_trades} trades used. No more trades today."
        return None

    def decide(self, sig: dict, at: time, edge: dict | None = None) -> tuple[int, str, str]:
        """(lots, why, code) for an alert card (entry, stop_loss, lot_size, kind, underlying). lots == 0: skip."""
        r = self.rules
        kind = str(sig.get("kind") or "")
        name = LEVEL_NAMES.get(kind, kind or "This")
        entry, stop, lot = float(sig.get("entry") or 0), float(sig.get("stop_loss") or 0), int(sig.get("lot_size") or 0)
        if not (entry > 0 and 0 < stop < entry and lot > 0):
            return 0, "No valid stop-loss on this alert.", "no_stop"
        worst = max(0.0, stop - r.gap_allowance_r * (entry - stop))      # where a jumped stop-loss might sell
        slip = r.slip_for(entry)
        one = loss_at_stop(entry, worst, lot, slip, r.brokerage)
        if not r.limits:      # "every alert": sized like the alert cards and the alert test (1 lot at least)
            return max(1, int(r.risk_per_trade // ((entry - stop) * lot))), "Every alert.", "taken"
        if at > r.last_entry:
            return 0, f"After {exit_label(r.last_entry)[:-5]}: too close to the {exit_label(r.exit_by)}.", "late"
        if kind not in r.levels:
            extra = " Buying after a big move is riskier." if kind == "MOVE" else ""
            return 0, f"{name} alerts are not in your paper trading levels.{extra}", "level"
        e = (edge or {}).get(kind) if r.use_track_record else None
        if e and e["n"] >= r.min_track_alerts and e["avg_r"] <= 0:
            return 0, (f"{name} alerts lost money after costs in the alert test ({e['avg_r']:+.2f}R per alert over "
                       f"{e['n']} past alerts)."), "track"
        stopped = self.stopped()
        if stopped:
            code = "daily_limit" if stopped.startswith("Daily") else "streak" if "in a row" in stopped else "max_trades"
            return 0, stopped, code
        if len(self.open()) >= r.max_open:
            return 0, f"{len(self.open())} paper trade{'s are' if len(self.open()) > 1 else ' is'} already open (your limit is {r.max_open} at a time).", "max_open"
        u = sig.get("underlying")
        mine = [p for p in self.taken if p.underlying == u]
        if r.one_per_symbol and mine:
            if not r.again_after_win:
                return 0, f"Already traded {u} today.", "symbol"
            if any(p.status == "open" for p in mine):
                return 0, f"A {u} paper trade is still open.", "symbol"
            if any(p.net() <= 0 for p in mine):
                return 0, f"Already traded {u} today and it didn't close in profit.", "symbol"
        cost_1r = round_trip_cost(entry, lot, r)
        if cost_1r > r.max_cost_r * (entry - stop) * lot:
            return 0, (f"Charges and slippage (about {rupee(cost_1r)} a lot) would eat more than {r.max_cost_r:.0%} of the "
                       f"planned {rupee((entry - stop) * lot)} risk."), "costs"
        jump = f" if the price jumps {r.gap_allowance_r:g}R past it" if r.gap_allowance_r > 0 else ""
        if one > r.risk_per_trade:
            return 0, (f"1 lot could lose about {rupee(one)} at the stop-loss{jump} (with charges), more than your "
                       f"{rupee(r.risk_per_trade)} risk per trade."), "lot_risk"
        room = self.room()
        if one > room:
            return 0, (f"1 lot could lose {rupee(one)}, more than the {rupee(room)} left of today's {rupee(r.daily_max_loss)} "
                       "loss limit (open trades counted at their stop-loss" + (", with the gap allowance" if r.gap_allowance_r > 0 else "")
                       + ")."), "room"
        cash, cost = r.capital - self.cash_in_use(), entry * (1 + slip) * lot
        if cost > cash:
            return 0, f"1 lot costs {rupee(cost)}, more than the {rupee(cash)} of your capital not already in a trade.", "cash"
        cap, lots, most = min(r.risk_per_trade, room), 1, r.max_lots or 500
        while lots < most and loss_at_stop(entry, worst, (lots + 1) * lot, slip, r.brokerage) <= cap \
                and (lots + 1) * cost <= cash:
            lots += 1
        loss = loss_at_stop(entry, stop, lots * lot, slip, r.brokerage)
        worse = loss_at_stop(entry, worst, lots * lot, slip, r.brokerage)
        return lots, (f"{lots} lot{'s' if lots > 1 else ''}: loses about {rupee(loss)} if the stop-loss is hit"
                      + (f", {rupee(worse)}{jump}" if r.gap_allowance_r > 0 else "")
                      + (f" (the {r.max_lots}-lot cap)" if r.max_lots and lots == r.max_lots else "") + "."), "taken"

    def open_position(self, sig: dict, lots: int, opened_at: str, note: str = "", exchange: str = "NSE",
                      expiry: str | None = None) -> Position:
        r = self.rules
        entry, stop = float(sig["entry"]), float(sig["stop_loss"])
        be_on = r.breakeven_at_r > 0 or r.protect_rupees > 0
        p = Position(underlying=str(sig["underlying"]), kind=str(sig.get("kind") or ""), action=str(sig.get("action") or ""),
                     option=str(sig.get("trading_symbol") or sig.get("option") or ""), lot_size=int(sig["lot_size"]),
                     lots=int(lots), entry=entry, stop0=stop, target=round(entry + r.target_r * (entry - stop), 2),
                     opened_at=opened_at, day=self.day, exchange=exchange, expiry=expiry, slippage=r.slip_for(entry),
                     brokerage=r.brokerage, be_at_r=r.breakeven_at_r, book_half=r.book_half and be_on,
                     trail_r=r.trail_r if be_on else 0.0, protect_rs=r.protect_rupees, profit_rs=r.profit_rupees,
                     stop_slip=r.stop_slip, note=note)
        self.taken.append(p)
        return p


def round_trip_cost(entry: float, lot: int, r: Rules) -> float:
    """Charges and slippage of buying and selling 1 lot at `entry` (the cost check compares it with 1R)."""
    return charges(entry * lot, entry * lot, 2, r.brokerage) + 2 * r.slip_for(entry) * entry * lot


def takeable(alerts: pd.DataFrame, r: Rules) -> pd.Series:
    """True for the alerts cheap enough for these rules to take (charges and slippage within max_cost_r of 1R)."""
    e, st, lot = (pd.to_numeric(alerts[c], errors="coerce") for c in ("entry", "stop_loss", "lot_size"))
    cost = pd.Series([round_trip_cost(x, n, r) if pd.notna(x) and pd.notna(n) else float("nan") for x, n in zip(e, lot)],
                     index=alerts.index, dtype=float)
    return cost <= r.max_cost_r * (e - st) * lot


def level_edge(alerts: pd.DataFrame, rules: Rules | None = None) -> dict:
    """{level: {"n", "avg_r"}} from priced alert-test rows (r_net = R after slippage and charges). With `rules`, a
    level is judged only on the alerts those rules could take: alerts the cost check skips anyway (stops so close
    that charges eat the trade) don't sink a level whose other alerts made money."""
    if alerts is None or alerts.empty or "r_net" not in alerts:
        return {}
    a = alerts[pd.to_numeric(alerts["r_net"], errors="coerce").notna()]
    if rules is not None and {"entry", "stop_loss", "lot_size"} <= set(a.columns):
        a = a[takeable(a, rules)]
    return {str(k): {"n": int(len(g)), "avg_r": round(float(g["r_net"].astype(float).mean()), 3)}
            for k, g in a.groupby("level")}


def priced_alerts(store, cfg) -> pd.DataFrame:
    """The alert test's alerts priced with real option candles, with r_net at the current settings."""
    from .backtest_alerts import with_rupees

    tr = store.plan_table("alert_test_trades")
    if tr.empty:
        return tr
    t = with_rupees(tr, cfg)
    return t[(t["priced_with"] == "option prices") & t["r_net"].notna()].reset_index(drop=True)


# ---- results ----------------------------------------------------------------------------------------------
def stats(ps: list[Position]) -> dict:
    """Win rate, rupees, R, drawdown and the worst day of a list of trades (closed ones only)."""
    closed = sorted((p for p in ps if p.status == "closed"), key=lambda p: (str(p.closed_at), str(p.opened_at)))
    out = {"trades": len(closed), "wins": 0, "losses": 0, "win_rate": 0.0, "net": 0.0, "avg": 0.0, "avg_r": 0.0,
           "profit_factor": None, "max_drawdown": 0.0, "worst_day": 0.0, "best_day": 0.0, "days": 0,
           "losing_days": 0, "largest_loss": 0.0, "largest_win": 0.0, "loss_streak": 0, "equity": [], "by_day": [],
           "by_exit": [], "by_level": []}
    if not closed:
        return out
    net = [p.net() for p in closed]
    rs = [p.r_mult() for p in closed]
    s = pd.Series(net)
    eq = s.cumsum()
    won, lost = s[s > 0].sum(), -s[s < 0].sum()
    streak = best = 0
    for v in net:
        streak = streak + 1 if v < 0 else 0
        best = max(best, streak)
    days: dict[str, list] = {}
    for p, v in zip(closed, net):
        days.setdefault(p.day, []).append(v)
    day_net = {d: sum(v) for d, v in days.items()}
    exits: dict[str, list] = {}
    for p, v in zip(closed, net):
        exits.setdefault(p.reason.replace(" (gap)", ""), []).append(v)
    levels: dict[str, list] = {}
    for p, v, r in zip(closed, net, rs):
        levels.setdefault(p.kind, []).append((v, r))
    out.update(
        wins=int((s > 0).sum()), losses=int((s < 0).sum()), win_rate=round(100 * float((s > 0).mean()), 1),
        net=round(float(s.sum()), 2), avg=round(float(s.mean()), 2), avg_r=round(float(pd.Series(rs).mean()), 3),
        profit_factor=round(float(won / lost), 2) if lost > 0 else None,
        max_drawdown=round(float((eq.cummax().clip(lower=0) - eq).max()), 2),
        worst_day=round(min(day_net.values()), 2), best_day=round(max(day_net.values()), 2), days=len(day_net),
        losing_days=sum(1 for v in day_net.values() if v < 0), largest_loss=round(float(s.min()), 2),
        largest_win=round(float(s.max()), 2), loss_streak=best,
        equity=[{"time": p.closed_at, "value": round(float(v), 2)} for p, v in zip(closed, eq)],
        by_day=[{"day": d, "trades": len(v), "wins": sum(1 for x in v if x > 0), "losses": sum(1 for x in v if x < 0),
                 "net": round(sum(v), 2)} for d, v in sorted(days.items(), reverse=True)],
        by_exit=sorted(({"exit": k, "trades": len(v), "net": round(sum(v), 2)} for k, v in exits.items()),
                       key=lambda x: -x["trades"]),
        by_level=sorted(({"level": k, "name": LEVEL_NAMES.get(k, k), "trades": len(v),
                          "win_rate": round(100 * sum(1 for a, _ in v if a > 0) / len(v), 1),
                          "avg_r": round(sum(b for _, b in v) / len(v), 3), "net": round(sum(a for a, _ in v), 2)}
                         for k, v in levels.items()), key=lambda x: -x["trades"]))
    return out


# ---- live paper trading (inside the collector) ------------------------------------------------------------
class PaperTrader:
    """Takes paper trades on the collector's alert cards and manages them on live option prices. Simulated
    only: it reads prices (get_ltp, or the option chain), it never sends an order."""

    def __init__(self, store, cfg: dict, groww=None, limiter=None, gate=None, now: datetime | None = None):
        self.store, self.cfg, self.groww, self.limiter, self.gate = store, cfg, groww, limiter, gate
        self.rules = rules_from(cfg)
        self.lock = threading.RLock()
        self.book: Day | None = None
        self.edge: dict = {}
        self._chain_at: dict[int, float] = {}
        self._price_misses: dict[int, int] = {}
        self.woke_at: datetime | None = None         # when the computer last woke from sleep (see watch_clock)
        self._clocks: tuple[float, float] | None = None
        self._wall, self._mono = _clock.time, _clock.monotonic   # tests pass their own clocks
        try:
            self.edge = level_edge(priced_alerts(store, cfg), self.rules)
        except Exception as e:
            log.warning("Paper trading: the alert test's track record could not be read (%s).", e)
        self.restore(now or now_ist())

    @property
    def enabled(self) -> bool:
        return self.rules.enabled

    # -- state --
    def restore(self, now: datetime) -> None:
        """Load today's paper trades (after a restart) and close any left open from an earlier day."""
        today = now.date().isoformat()
        rows = self.store.paper_rows(statuses=("open",))
        for r in rows.itertuples(index=False):
            p = Position.from_json(r.data)
            p.id = int(r.id)
            if p.day < today or now.time() >= self.rules.exit_by:
                px = p.last_price if p.last_price is not None else p.entry
                p.close(p.last_time or now.isoformat(), px,
                        f"closed at its last seen price ₹{px:,.2f}: the app wasn't running at {self.rules.exit_by:%H:%M}")
                self.store.paper_update(p.id, p.to_row())
                log.warning("PAPER: %s %s closed at its last seen price ₹%.2f (the app wasn't running at the exit time). "
                            "Net %s.", p.action, p.option, px, rupee(p.net()))
        self.book = Day(self.rules, today, self._load_day(today))

    def _load_day(self, day: str) -> list[Position]:
        rows = self.store.paper_rows(day=day, statuses=("open", "closed"))
        out = []
        for r in rows.itertuples(index=False):
            p = Position.from_json(r.data)
            p.id = int(r.id)
            out.append(p)
        return out

    def _day(self, now: datetime) -> Day:
        today = now.date().isoformat()
        if self.book is None or self.book.day != today:
            self.book = Day(self.rules, today, self._load_day(today))
        return self.book

    def _save(self, p: Position) -> None:
        try:
            if p.id is None:
                p.id = self.store.paper_add(p.to_row())
            else:
                self.store.paper_update(p.id, p.to_row())
        except Exception as e:
            log.warning("Paper trading: could not save a paper trade (%s).", e)

    # -- the computer sleeping --
    def watch_clock(self, now: datetime | None = None) -> float:
        """Notice the computer sleeping: the wall clock runs on through sleep, the monotonic clock doesn't (macOS and
        Linux). Trades open across a sleep are marked, because nothing watched their stop-loss or target, and new
        trades wait WAKE_WAIT_MIN after it wakes. Returns the seconds slept since the last call."""
        with self.lock:
            wall, mono = self._wall(), self._mono()
            last, self._clocks = self._clocks, (wall, mono)
            slept = (wall - last[0]) - (mono - last[1]) if last else 0.0
            if slept < SLEEP_MIN_S:
                return 0.0
            now = now or now_ist()
            self.woke_at = now
            opens = self.book.open() if self.book else []
            for p in opens:
                p.unwatched_min = round(p.unwatched_min + slept / 60, 1)
                self._save(p)
        if opens or is_market_open(self.cfg, now):     # quiet about sleeps overnight
            log.warning("PAPER: the computer was asleep for %.0f minutes, until %s.%s New paper trades wait %d minutes.",
                        slept / 60, now.strftime("%H:%M"),
                        f" Nothing watched the {len(opens)} open trade(s) meanwhile." if opens else "", WAKE_WAIT_MIN)
        return slept

    def _just_woke(self, now: datetime) -> str:
        """Why a new trade waits, if the computer woke from sleep less than WAKE_WAIT_MIN ago."""
        if self.woke_at is None or now - self.woke_at >= timedelta(minutes=WAKE_WAIT_MIN):
            return ""
        at = self.woke_at.time()
        return (f"The computer was asleep until {at.hour % 12 or 12}:{at.minute:02d} {'PM' if at.hour >= 12 else 'AM'}. "
                f"New paper trades wait {WAKE_WAIT_MIN} minutes after it wakes, so that prices are watched without gaps.")

    # -- alerts --
    def on_card(self, card: dict, exchange: str = "NSE", expiry: str | None = None,
                now: datetime | None = None) -> Position | None:
        """A new alert card: take it as a paper trade or record why not. Returns the new trade, if taken."""
        if not self.enabled:
            return None
        now = now or now_ist()
        with self.lock:
            self.watch_clock(now)        # an alert can arrive before the paper loop notices the computer woke
            day = self._day(now)
            woke = self._just_woke(now)
            lots, why, code = (0, woke, "asleep") if woke else day.decide(card, now.time(), self.edge)
            if not lots:
                row = {"day": day.day, "time": now.isoformat(), "underlying": card.get("underlying"),
                       "kind": card.get("kind"), "action": card.get("action"), "option": card.get("trading_symbol"),
                       "status": "skipped", "reason": why, "pnl": None,
                       "data": json.dumps({"code": code, "signal_time": str(card.get("time")),
                                           **{k: card.get(k) for k in ("entry", "stop_loss", "target", "lot_size", "lots")}},
                                          default=str)}
                try:
                    self.store.paper_add(row)
                except Exception as e:
                    log.warning("Paper trading: could not save a skipped alert (%s).", e)
                log.info("PAPER SKIP: %s %s. %s", card.get("action"), card.get("trading_symbol"), why)
                return None
            p = day.open_position(card, lots, now.isoformat(), note=why, exchange=exchange, expiry=expiry)
            p.last_price, p.last_time = p.entry, now.isoformat()
            self._save(p)
            log.info("PAPER TRADE (simulated, no order sent): bought %d lot(s) of %s at ₹%.2f, stop-loss ₹%.2f, target "
                     "₹%.2f. %s", p.lots, p.option, p.entry, p.stop0, p.target, why)
            return p

    # -- prices --
    def on_price(self, option: str, price: float, now: datetime | None = None) -> int:
        """A live price for an option: move every open paper trade on it. Returns trades updated."""
        now = now or now_ist()
        n = 0
        with self.lock:
            for p in self._day(now).open():
                if p.option == option and price and price > 0:
                    was = (p.status, p.stop, len(p.legs))
                    p.step(now.isoformat(), price, price, price, price, tick=True)
                    self._save(p)
                    n += 1
                    if (p.status, p.stop, len(p.legs)) != was:
                        self._announce(p, was)
        return n

    def _announce(self, p: Position, was: tuple) -> None:
        if p.status == "closed":
            log.info("PAPER EXIT: %s %s, %s at ₹%.2f. Net %s (%+.2fR).", p.action, p.option, p.reason,
                     p.legs[-1]["price"], rupee(p.net()), p.r_mult())
        elif len(p.legs) > was[2]:
            log.info("PAPER: %s %s, %s; stop-loss now ₹%.2f.", p.action, p.option, p.legs[-1]["why"], p.stop)
        elif p.stop > was[1]:
            log.info("PAPER: %s %s stop-loss moved to ₹%.2f (%s).", p.action, p.option, p.stop, p.stop_moves[-1]["why"])

    def _ltp(self, opens: list[Position]) -> dict[str, float]:
        """Latest option prices: one get_ltp call (FNO segment) for all, the option chain for any it misses."""
        import time as _t

        out: dict[str, float] = {}
        if self.groww is None:
            return out
        keys = {f"{p.exchange}_{p.option}": p.option for p in opens}
        try:
            if self.limiter:
                self.limiter.acquire()
            resp = self.groww.get_ltp(segment="FNO", exchange_trading_symbols=tuple(keys)) or {}
            for k, opt in keys.items():
                v = resp.get(k)
                v = v.get("ltp") if isinstance(v, dict) else v
                if v is not None and float(v) > 0:
                    out[opt] = float(v)
        except Exception as e:
            log.debug("paper get_ltp: %s", e)
        for p in opens:
            if p.option in out or not p.expiry or (self.gate and not self.gate.ok("option chain")):
                continue
            if _t.time() - self._chain_at.get(id(p), 0) < 2 * self.rules.poll_seconds:
                continue
            self._chain_at[id(p)] = _t.time()
            try:
                from .optionchain import chain_to_frame

                if self.limiter:
                    self.limiter.acquire()
                _spot, ch = chain_to_frame(self.groww.get_option_chain(exchange=p.exchange, underlying=p.underlying,
                                                                       expiry_date=p.expiry))
                row = ch[ch["trading_symbol"] == p.option]
                if not row.empty and pd.notna(row["ltp"].iloc[0]) and float(row["ltp"].iloc[0]) > 0:
                    out[p.option] = float(row["ltp"].iloc[0])
            except Exception as e:
                log.debug("paper option chain %s: %s", p.option, e)
        return out

    def poll_once(self, now: datetime | None = None) -> int:
        """Price every open paper trade once; at the exit time, sell what is still open. Returns trades priced."""
        now = now or now_ist()
        with self.lock:
            opens = self._day(now).open()
        if not opens:
            return 0
        prices = self._ltp(opens)
        n = 0
        for p in opens:
            px = prices.get(p.option)
            if px:
                n += self.on_price(p.option, px, now) and 1
                self._price_misses.pop(id(p), None)
            else:
                k = self._price_misses[id(p)] = self._price_misses.get(id(p), 0) + 1
                if k in (10, 100):
                    log.warning("PAPER: no live price for %s for a while; its stop-loss and target are checked when "
                                "prices come back.", p.option)
        if now.time() >= self.rules.exit_by:
            with self.lock:
                for p in self._day(now).open():
                    px = p.last_price if p.last_price is not None else p.entry
                    was = (p.status, p.stop, len(p.legs))
                    p.close(now.isoformat(), px, exit_label(self.rules.exit_by))
                    self._save(p)
                    self._announce(p, was)
        return n

    def loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                now = now_ist()
                self.watch_clock(now)
                if self.enabled and (is_market_open(self.cfg, now) or (self.book and self.book.open())):
                    self.poll_once(now)
            except Exception as e:
                log.warning("Paper trading error: %s: %s", type(e).__name__, e)
            stop.wait(self.rules.poll_seconds)


# ---- moment by moment: what the dashboard's popups announce ---------------------------------------------------
def trade_events(p: Position) -> list[dict]:
    """A paper trade's moments, in order: taken, half booked (or the stop moved to break-even without booking),
    and closed. Each has a key that never changes (trade id + what happened), so the dashboard pops each moment
    up once. Trailing-stop steps are left out: they can come every few seconds."""
    lot = max(1, int(p.lot_size))
    base = {"trade_id": p.id, "day": p.day, "opened_at": p.opened_at, "underlying": p.underlying, "kind": p.kind,
            "level_name": LEVEL_NAMES.get(p.kind, p.kind), "action": p.action, "option": p.option,
            "expiry": str(p.expiry)[:10] if p.expiry else None, "lots": int(p.lots), "lot_size": lot,
            "entry": round(p.entry, 2)}
    out = [{**base, "key": f"{p.id}:open", "type": "open", "time": p.opened_at, "qty": p.qty,
            "stop": round(p.stop0, 2), "target": round(p.target, 2), "premium": round(p.fill * p.qty, 2),
            "risk_rupees": round(p.risk_rupees, 2),
            "stop_pct": round(100 * (p.entry - p.stop0) / p.entry, 1) if p.entry else None,
            "target_pct": round(100 * (p.target - p.entry) / p.entry, 1) if p.entry else None,
            "lot_cost": round(p.entry * lot, 2),
            "lot_loss": round(loss_at_stop(p.entry, p.stop0, lot, p.slippage, p.brokerage), 2), **p.plan()}]

    def stop_at(t: str) -> float:
        moved = [m["stop"] for m in p.stop_moves if str(m["time"]) <= str(t)]
        return round(moved[-1] if moved else p.stop0, 2)

    final = len(p.legs) - 1 if p.status == "closed" else len(p.legs)
    left = p.qty
    booked_at = set()
    for i, lg in enumerate(p.legs[:final]):
        left -= int(lg["qty"])
        booked_at.add(str(lg["time"]))
        out.append({**base, "key": f"{p.id}:sold{i}", "type": "booked", "time": lg["time"], "qty": int(lg["qty"]),
                    "lots_sold": int(lg["qty"]) // lot, "lots_left": left // lot, "price": lg["price"], "why": lg["why"],
                    "stop": stop_at(lg["time"]), "chg_pct": round(100 * (lg["price"] / p.entry - 1), 1) if p.entry else None})
    be = next((m for m in p.stop_moves if m.get("why") == "break-even"), None)
    if be and str(be["time"]) not in booked_at and not (p.status == "closed" and str(be["time"]) == str(p.closed_at)):
        out.append({**base, "key": f"{p.id}:breakeven", "type": "breakeven", "time": be["time"], "stop": round(be["stop"], 2)})
    if p.status == "closed" and p.legs:
        last = p.legs[-1]
        out.append({**base, "key": f"{p.id}:close", "type": "close", "time": p.closed_at or last["time"],
                    "reason": p.reason, "price": last["price"], "qty": int(last["qty"]), "net": round(p.net(), 2),
                    "r": round(p.r_mult(), 2), "exit_avg": p.money()["exit_avg"],
                    "chg_pct": round(100 * (last["price"] / p.entry - 1), 1) if p.entry else None})
    out.sort(key=lambda e: str(e["time"]))      # stable: same-time moments keep the order above
    return out


def events(store, day: str, limit: int = 40) -> list[dict]:
    """Every paper trade moment of one day, oldest first (the last `limit` of them)."""
    out: list[dict] = []
    for r in store.paper_rows(day=day, statuses=("open", "closed")).itertuples(index=False):
        try:
            p = Position.from_json(r.data)
        except (TypeError, ValueError):
            continue
        p.id = int(r.id)
        out += trade_events(p)
    out.sort(key=lambda e: str(e["time"]))
    return out[-limit:]


# ---- the dashboard's view of the paper account ------------------------------------------------------------
def account_view(store, cfg: dict, now: datetime | None = None, limit: int = 500) -> dict:
    rules = rules_from(cfg)
    now = now or now_ist()
    tr = track_record(store, cfg)
    rows = store.paper_rows()
    taken, skipped = [], []
    for r in rows.itertuples(index=False):
        if r.status == "skipped":
            d = {}
            try:
                d = json.loads(r.data or "{}")
            except ValueError:
                pass
            skipped.append({"id": int(r.id), "day": r.day, "time": r.time, "underlying": r.underlying, "kind": r.kind,
                            "level_name": LEVEL_NAMES.get(r.kind, r.kind), "action": r.action, "option": r.option,
                            "reason": r.reason, **{k: d.get(k) for k in ("code", "entry", "stop_loss", "target", "lot_size")}})
            continue
        p = Position.from_json(r.data)
        p.id = int(r.id)
        taken.append(p)
    today = now.date().isoformat()
    days = sorted({p.day for p in taken} | {s["day"] for s in skipped})
    shown = today if (today in days or is_market_open(cfg, now) or not days) else days[-1]
    book = Day(rules, shown, [p for p in taken if p.day == shown])
    open_ = book.open()
    market = is_market_open(cfg, now)
    for p in open_:
        try:
            age = (now - datetime.fromisoformat(p.last_time)).total_seconds() if p.last_time else 0
        except (TypeError, ValueError):
            age = 0
        p.stale = ("price" if market and age > 60 else
                   "unclosed" if not market and (p.day < today or now.time() >= rules.exit_by) else "")
    s = stats(taken)
    closed_today = [p for p in book.taken if p.status == "closed"]
    return {
        "enabled": rules.enabled, "rules": describe(rules), "settings": paper_settings(cfg),
        "warnings": warnings(rules) + (level_warnings(rules, tr["edge"], tr["lot_fit"]) if rules.enabled else []),
        "track": {k: {**v, "skipped": bool(rules.use_track_record and v["n"] >= rules.min_track_alerts and v["avg_r"] <= 0)}
                  for k, v in tr["edge"].items()},
        "limits": {"risk_per_trade": round(rules.risk_per_trade), "daily_max_loss": round(rules.daily_max_loss),
                   "max_trades": rules.max_trades, "max_open": rules.max_open, "capital": rules.capital},
        "day": {"day": shown, "is_today": shown == today, "realised": round(book.realised(), 2),
                "open_pnl": round(sum(p.net() for p in open_) , 2), "worst_case": round(book.worst_case(), 2),
                "room": round(book.room(), 2), "trades": len(book.taken), "stopped": book.stopped(),
                "loss_streak": book.loss_streak(),
                "unwatched": sum(1 for p in book.taken if p.unwatched_min > 0),
                "open": [dict(p.view(), stale=getattr(p, "stale", "")) for p in open_],
                "closed": [p.view() for p in sorted(closed_today, key=lambda p: str(p.closed_at), reverse=True)],
                "skipped": [x for x in skipped if x["day"] == shown][::-1]},
        "history": {**{k: v for k, v in s.items()},
                    "skipped": len(skipped),
                    "unwatched": sum(1 for p in taken if p.unwatched_min > 0),
                    "trades_list": [p.view() for p in sorted(taken, key=lambda p: str(p.opened_at), reverse=True)][:limit],
                    "skipped_list": skipped[::-1][:limit],
                    "skip_reasons": _skip_counts(skipped)},
    }


SKIP_LABELS = {"late": "After the last entry time", "level": "Level not in your paper levels",
               "track": "Level lost money in the alert test", "no_stop": "No valid stop-loss",
               "daily_limit": "Daily loss limit reached", "streak": "Losing trades in a row",
               "max_trades": "Trades per day used up", "max_open": "A trade was already open",
               "symbol": "Already traded that symbol", "costs": "Charges too big for the risk",
               "lot_risk": "1 lot risks more than your limit", "room": "Not enough of the daily limit left",
               "cash": "Not enough capital for 1 lot", "asleep": "The computer had just woken from sleep"}


def _skip_counts(skipped: list[dict]) -> list[dict]:
    c: dict[str, int] = {}
    for s in skipped:
        c[s.get("code") or "other"] = c.get(s.get("code") or "other", 0) + 1
    return sorted(({"code": k, "label": SKIP_LABELS.get(k, k), "alerts": v} for k, v in c.items()), key=lambda x: -x["alerts"])


# ---- the paper rules on past alerts -----------------------------------------------------------------------
def _replay(alerts: pd.DataFrame, paths: dict, rules: Rules, walk_forward: bool = True) -> tuple[list, list]:
    """Replay the alert test's priced alerts day by day under `rules`, one decision at a time in the order they
    fired, with every open trade moved through its option candles up to that moment (so the limits see exactly
    what they would have seen live). The track record filter uses only earlier days."""
    taken, skipped = [], []
    if alerts.empty:
        return taken, skipped
    a = alerts.assign(t_epoch=pd.to_datetime(alerts["time"], utc=True).astype("int64") // 10**9).sort_values("t_epoch")
    days = sorted(a["date"].unique())
    judged = None                         # the alerts these rules could take, worked out once (not once a day)
    if walk_forward and rules.use_track_record:
        judged = a[takeable(a, rules)] if {"entry", "stop_loss", "lot_size"} <= set(a.columns) else a
    for d in days:
        edge = level_edge(judged[judged["date"] < d]) if judged is not None else None
        day = Day(rules, d)
        bars: dict[int, list] = {}
        pos: dict[int, int] = {}

        def advance(until: float) -> None:
            for p in day.open():
                b, i = bars[id(p)], pos[id(p)]
                while i < len(b) and b[i][0] + 300 <= until and p.status == "open":
                    t = datetime.fromtimestamp(b[i][0] + 300, IST).isoformat()
                    p.step(t, *b[i][1:5])
                    i += 1
                pos[id(p)] = i

        for r in a[a["date"] == d].itertuples(index=False):
            at = int(r.t_epoch) + 300                              # the alert candle's close: when it fired
            advance(at)
            sig = {"underlying": r.underlying, "kind": r.level, "action": r.action, "trading_symbol": r.option,
                   "entry": r.entry, "stop_loss": r.stop_loss, "lot_size": r.lot_size}
            when = datetime.fromtimestamp(at, IST)
            lots, why, code = day.decide(sig, when.time(), edge)
            if not lots:
                skipped.append({"day": d, "time": when.isoformat(), "underlying": r.underlying, "kind": r.level,
                                "action": r.action, "option": r.option, "reason": why, "code": code,
                                "alert_r": None if pd.isna(r.r_net) else round(float(r.r_net), 3)})
                continue
            p = day.open_position(sig, lots, when.isoformat(), note=why,
                                  expiry=None if pd.isna(getattr(r, "expiry", None)) else str(r.expiry))
            p.last_price, p.last_time = p.entry, when.isoformat()
            bars[id(p)] = paths.get(int(r.id), [])
            pos[id(p)] = 0
        advance(float("inf"))
        for p in day.open():
            px = p.last_price if p.last_price is not None else p.entry
            last = datetime.fromtimestamp(bars[id(p)][-1][0] + 300, IST).isoformat() if bars[id(p)] else p.opened_at
            p.close(last, px, exit_label(rules.exit_by) if bars[id(p)] else "no later prices")
        taken += day.taken
    return taken, skipped


def variants(rules: Rules) -> list[tuple[str, str, Rules]]:
    plain = replace(rules, breakeven_at_r=0.0, book_half=False, trail_r=0.0, protect_rupees=0.0, profit_rupees=0.0)
    every = replace(rules, limits=False, levels=ALL_LEVELS, use_track_record=False, breakeven_at_r=0.0,
                    book_half=False, trail_r=0.0, target_r=2.0, protect_rupees=0.0, profit_rupees=0.0)
    return [("rules", "Your paper rules", rules),
            ("plain", "Same, without break-even and trailing (stop or 2R target only)", plain),
            ("every", "Every alert, no limits (as in the alert test)", every)]


def what_ifs(rules: Rules) -> list[tuple[str, str, Rules]]:
    """Your rules, then one change at a time, then the changes together (only changes that differ from now)."""
    changes = []
    if "MOVE" not in rules.levels:
        changes.append(("move", "Also take fast-move alerts", lambda r: replace(r, levels=tuple(r.levels) + ("MOVE",))))
    if rules.max_cost_r > 0.2 + 1e-9:
        changes.append(("cost20", "Skip when costs are over 20% of the planned loss", lambda r: replace(r, max_cost_r=0.2)))
    if rules.max_cost_r > 0.1 + 1e-9:
        changes.append(("cost10", "Skip when costs are over 10% of the planned loss", lambda r: replace(r, max_cost_r=0.1)))
    if rules.last_entry > time(13, 0):
        changes.append(("before1", "No new trades after 1:00 PM", lambda r: replace(r, last_entry=time(13, 0))))
    if rules.one_per_symbol and not rules.again_after_win:
        changes.append(("again", "Trade a stock again once its trade closes in profit",
                        lambda r: replace(r, again_after_win=True)))
    out = [("now", "Your rules as they are", rules)] + [(c, n, f(rules)) for c, n, f in changes]
    together = [(c, f) for c, _, f in changes if not (c == "cost20" and any(x[0] == "cost10" for x in changes))]
    if len(together) >= 2:
        r = rules
        for _, f in together:
            r = f(r)
        out.append(("all", "All of these together", r))
    return out


def _r_summary(taken: list, split: str | None) -> dict:
    """R totals overall and in each half of the period (a change that helps in only one half is likely luck)."""
    closed = [p for p in taken if p.status == "closed"]
    first = sum(p.r_mult() for p in closed if split and p.day < split)
    second = sum(p.r_mult() for p in closed if not split or p.day >= split)
    return {"sum_r": round(first + second, 2), "r_first": round(first, 2), "r_second": round(second, 2),
            "n_first": sum(1 for p in closed if split and p.day < split),
            "n_second": sum(1 for p in closed if not split or p.day >= split)}


def lot_fit(alerts: pd.DataFrame, rules: Rules) -> dict:
    """How many past alerts 1 lot would fit: its stop-loss loss within the risk per trade, its cost within capital."""
    if alerts.empty:
        return {"alerts": 0}
    cost, loss = [], []
    for r in alerts.itertuples(index=False):
        lot, e, st = int(r.lot_size), float(r.entry), float(r.stop_loss)
        cost.append(e * (1 + rules.slip_for(e)) * lot)
        loss.append(loss_at_stop(e, max(0.0, st - rules.gap_allowance_r * (e - st)), lot, rules.slip_for(e), rules.brokerage))
    c, lo = pd.Series(cost), pd.Series(loss)
    ok_risk, ok_cash = lo <= rules.risk_per_trade, c <= rules.capital
    return {"alerts": len(c), "fit_risk": int(ok_risk.sum()), "fit_cash": int(ok_cash.sum()),
            "fit_both": int((ok_risk & ok_cash).sum()), "median_lot_cost": round(float(c.median())),
            "median_lot_loss": round(float(lo.median()))}


_test_cache: dict = {}
_track_cache: dict = {}


def track_record(store, cfg: dict) -> dict:
    """The alert test's record per level and how many alerts 1 lot fits, at the current settings (cached per alert
    test run and limits: the dashboard asks every few seconds)."""
    rules = rules_from(cfg)
    try:
        meta_t = store.plan_table("alert_test_meta")
        ran = json.loads(meta_t["json"].iloc[0]).get("ran_at") if not meta_t.empty else None
    except Exception:
        ran = None
    key = (ran, rules.capital, rules.risk_per_trade, rules.gap_allowance_r, rules.max_cost_r, rules.slippage,
           rules.slippage_floor_ticks, rules.stop_slip, rules.brokerage, id(store))
    if key not in _track_cache:
        out = {"edge": {}, "lot_fit": {"alerts": 0}}
        if ran:
            a = priced_alerts(store, cfg)
            if not a.empty:
                out = {"edge": level_edge(a, rules), "lot_fit": lot_fit(a, rules)}
        _track_cache.clear()
        _track_cache[key] = out
    return _track_cache[key]


def paper_test(store, cfg: dict) -> dict:
    """The paper rules replayed on the last alert test (real option prices). Cached per alert test and rules."""
    meta_t = store.plan_table("alert_test_meta")
    meta = json.loads(meta_t["json"].iloc[0]) if not meta_t.empty else None
    if not meta:
        return {"state": "no_alert_test", "rules": describe(rules_from(cfg)), "warnings": warnings(rules_from(cfg))}
    rules = rules_from(cfg)
    key = (meta.get("ran_at"), rules, id(store))
    if key in _test_cache:
        return _test_cache[key]
    alerts = priced_alerts(store, cfg)
    pt = store.plan_table("alert_test_paths")
    if pt.empty or "id" not in alerts:
        out = {"state": "no_paths", "meta": meta, "rules": describe(rules), "warnings": warnings(rules),
               "priced": int(len(alerts))}
        _test_cache.clear()
        _test_cache[key] = out
        return out
    paths = {int(i): json.loads(p) for i, p in zip(pt["id"], pt["path"])}
    alerts = alerts[alerts["id"].isin(list(paths))]
    res = []
    main = None
    for code, name, r in variants(rules):
        taken, skipped = _replay(alerts, paths, r)
        s = stats(taken)
        res.append({"code": code, "name": name, **{k: s[k] for k in (
            "trades", "wins", "losses", "win_rate", "net", "avg", "avg_r", "profit_factor", "max_drawdown",
            "worst_day", "best_day", "days", "losing_days", "largest_loss", "loss_streak")}, "skipped": len(skipped)})
        if code == "rules":
            main = {**s, "skipped": len(skipped), "skip_reasons": _skip_counts(skipped),
                    "trades_list": [p.view() for p in sorted(taken, key=lambda p: str(p.opened_at), reverse=True)],
                    "skipped_list": skipped[::-1][:1500],
                    "days_limit_hit": len({x["day"] for x in skipped if x["code"] in ("daily_limit", "streak")}),
                    "gap_exits": sum(1 for p in taken if p.status == "closed" and "(gap)" in p.reason),
                    "over_limit": [p.view() for p in sorted(taken, key=lambda p: p.net())
                                   if p.status == "closed" and p.net() < -r.risk_per_trade - 0.5]}
    days = sorted(alerts["date"].unique())
    split = days[len(days) // 2] if len(days) >= 2 else None
    tried = []
    for code, name, r in what_ifs(rules):
        taken, skipped = _replay(alerts, paths, r)
        s = stats(taken)
        tried.append({"code": code, "name": name, **{k: s[k] for k in (
            "trades", "wins", "losses", "net", "avg_r", "worst_day", "largest_loss", "max_drawdown")},
            **_r_summary(taken, split)})
    out = {"state": "done", "meta": meta, "rules": describe(rules),
           "warnings": warnings(rules) + level_warnings(rules, level_edge(alerts, rules)),
           "alerts": int(len(alerts)), "days": int(alerts["date"].nunique()), "main": main, "variants": res,
           "what_ifs": tried, "split_day": split, "lot_fit": lot_fit(alerts, rules),
           "risk_per_trade": round(rules.risk_per_trade), "daily_max_loss": round(rules.daily_max_loss),
           "capital": rules.capital, "stop_slip_pct": round(rules.stop_slip * 100, 2)}
    _test_cache.clear()
    _test_cache[key] = out
    return out


def main(argv=None) -> None:
    import argparse

    from .config import ROOT, load_config
    from .storage import Store

    ap = argparse.ArgumentParser(description="Paper rules on the last alert test (no Groww calls, no orders).")
    ap.add_argument("--trades", type=int, default=0, help="also print the last N trades")
    a = ap.parse_args(argv)
    cfg = load_config()
    store = Store(ROOT / cfg["storage"]["sqlite_path"])
    out = paper_test(store, cfg)
    print("\n".join("• " + x for x in out["rules"]))
    for w in out.get("warnings") or []:
        print("⚠", w)
    if out["state"] != "done":
        print("\nNo results:", {"no_alert_test": "run the alert test first (python -m algotrade.backtest_alerts).",
                                 "no_paths": "run the alert test again: it now saves the option prices the paper test needs."}[out["state"]])
        return
    m = out["meta"]
    print(f"\nAlerts {m['from']} to {m['to']}: {out['alerts']} priced with real option prices on {out['days']} days.")
    for v in out["variants"]:
        pf = f"{v['profit_factor']:.2f}" if v["profit_factor"] is not None else "–"
        print(f"\n{v['name']}\n  trades {v['trades']} (skipped {v['skipped']}), wins {v['wins']}, losses {v['losses']}, "
              f"win rate {v['win_rate']}%, net {rupee(v['net'])}, avg {v['avg_r']:+.2f}R, profit factor {pf}, "
              f"worst day {rupee(v['worst_day'])}, largest loss {rupee(v['largest_loss'])}, max drawdown "
              f"{rupee(-v['max_drawdown'])}, losing days {v['losing_days']} of {v['days']}")
    f = out["lot_fit"]
    print(f"\n1 lot fits {f['fit_both']} of {f['alerts']} alerts (risk within {rupee(out['risk_per_trade'])}: {f['fit_risk']}, "
          f"cost within capital: {f['fit_cash']}). A typical lot costs {rupee(f['median_lot_cost'])} and loses "
          f"{rupee(f['median_lot_loss'])} at its stop-loss.")
    print(f"\nWhat if (R = planned losses; halves split at {out['split_day']}):")
    for w in out["what_ifs"]:
        print(f"  {w['name']:<52} {w['trades']:>4} trades  {w['sum_r']:+7.1f}R  (first half {w['r_first']:+.1f}R, "
              f"second half {w['r_second']:+.1f}R)  net {rupee(w['net'])}, largest loss {rupee(w['largest_loss'])}")
    mm = out["main"]
    print("\nWhy alerts were skipped:", ", ".join(f"{x['label']} {x['alerts']}" for x in mm["skip_reasons"]) or "none")
    for p in mm["trades_list"][:a.trades]:
        print(f"  {p['opened_at'][:16]} {p['underlying']:<10} {p['action']} {p['option']:<28} {p['lots']} lot "
              f"entry {p['entry']:.2f} stop {p['stop0']:.2f} -> {p['reason']:<22} {rupee(p['net']):>8} ({p['r']:+.2f}R)")


if __name__ == "__main__":
    main()
