"""Mid-day rules lock.

While the market is open, a change to the paper rules or the risk settings that adds risk or trades is not applied
at once: it is kept in data/settings_pending.json and applied once the market has closed, so it starts with the next
session. A change that only lowers risk (a smaller risk per trade, fewer trades, the track record switched on, a
level taken out, ...) applies at once, and so does switching paper trading on or off. Outside market hours every
change applies at once, as before.

Rushed mid-day changes (a much bigger risk per trade, the track record switched off to get more trades) caused the
biggest paper loss so far; this keeps a session on the rules it started with.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime

from . import config
from .timeutil import is_market_open

PENDING = "data/settings_pending.json"

# The paper rules and the risk settings. Everything else in Settings (what the plan covers, paper trading on/off)
# saves at once.
LOCKED = ("capital", "risk_per_trade_pct", "daily_max_loss_pct", "max_trades_per_day", "max_open_positions",
          "paper_levels", "paper_use_track_record", "paper_last_entry", "paper_stop_after_losses",
          "paper_again_after_win", "paper_breakeven_at_r", "paper_book_half", "paper_trail_r", "paper_target_r",
          "paper_max_cost_r", "paper_max_lots", "paper_gap_allowance_r", "paper_protect_rupees", "paper_profit_rupees")

LABELS = {"capital": "Capital", "risk_per_trade_pct": "Risk per trade", "daily_max_loss_pct": "Daily loss limit",
          "max_trades_per_day": "Trades a day", "max_open_positions": "Open at a time",
          "paper_levels": "Alerts to take", "paper_use_track_record": "Skip levels that lost money",
          "paper_last_entry": "No new trades after", "paper_stop_after_losses": "Stop after losses in a row",
          "paper_again_after_win": "Trade a stock again after a win", "paper_breakeven_at_r": "Break-even at +R",
          "paper_book_half": "Book half at break-even", "paper_trail_r": "Trail the stop (R behind)",
          "paper_target_r": "Target (R)", "paper_max_cost_r": "Skip if costs are over",
          "paper_max_lots": "Lots a trade at most", "paper_gap_allowance_r": "Allow for a jump past the stop (R)",
          "paper_protect_rupees": "Break-even at ₹ profit", "paper_profit_rupees": "Sell everything at ₹ profit"}

_LOWER_IS_SAFER = ("capital", "risk_per_trade_pct", "daily_max_loss_pct", "max_trades_per_day", "max_open_positions",
                   "paper_max_cost_r", "paper_last_entry")
_lock = threading.Lock()


def _norm(key: str, v):
    return config.SETTING_KEYS[key][2](v)


def current(cfg: dict) -> dict:
    """The running value of every locked setting, in the form the dashboard sends it."""
    from .paper import paper_settings

    p, r = paper_settings(cfg), cfg.get("risk") or {}
    out = {"capital": float(cfg.get("capital", 100000)), "risk_per_trade_pct": float(r.get("risk_per_trade_pct", 1.0)),
           "daily_max_loss_pct": float(r.get("daily_max_loss_pct", 3.0)),
           "max_trades_per_day": int(r.get("max_trades_per_day", 2)), "max_open_positions": int(r.get("max_open_positions", 1))}
    for name, (section, key, _typ) in config.SETTING_KEYS.items():
        if section == "paper" and name in LOCKED and p.get(key) is not None:
            out[name] = _norm(name, p[key])
    return out


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) < 1e-9
    if isinstance(a, list) and isinstance(b, list):
        return sorted(a) == sorted(b)
    return a == b


def safer(key: str, old, new) -> bool:
    """True when `new` only lowers risk or the number of trades compared with `old` (so it may apply mid-day)."""
    if key in _LOWER_IS_SAFER:
        return new <= old
    if key in ("paper_stop_after_losses", "paper_max_lots"):      # 0 = off / no cap: the loosest setting
        return new != 0 and (old == 0 or new <= old)
    if key == "paper_gap_allowance_r":                            # a bigger allowance sizes trades smaller
        return new >= old
    if key == "paper_use_track_record":
        return bool(new) or not old
    if key == "paper_again_after_win":
        return not new or bool(old)
    if key == "paper_levels":
        return set(new) <= set(old)
    return False      # how a trade is managed (break-even, half booking, trailing, target, ₹ profit): a rule change, it waits


def split(cfg: dict, vals: dict, now: datetime) -> tuple[dict, dict]:
    """(save now, wait for the close) for new setting values. Outside market hours everything saves now. Values
    that don't change anything save now (a no-op)."""
    if not is_market_open(cfg, now):
        return dict(vals), {}
    cur = current(cfg)
    now_vals, later = {}, {}
    for k, v in vals.items():
        if k not in LOCKED or k not in cur:
            now_vals[k] = v
            continue
        new, old = _norm(k, v), cur[k]
        (now_vals if _same(new, old) or safer(k, old, new) else later)[k] = v
    return now_vals, later


# ---- pending changes ------------------------------------------------------------------------------------------
def read_pending() -> dict:
    try:
        o = json.loads((config.ROOT / PENDING).read_text())
        return o if isinstance(o, dict) and isinstance(o.get("values"), dict) and o["values"] else {}
    except (OSError, ValueError):
        return {}


def _write(o: dict | None) -> None:
    p = config.ROOT / PENDING
    if not o:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(o, indent=1, default=str))
    os.replace(tmp, p)


def add_pending(vals: dict, now: datetime) -> dict:
    """Keep `vals` to apply after the close (merged with changes already waiting)."""
    with _lock:
        o = read_pending()
        values = {**(o.get("values") or {}), **vals}
        o = {"day": now.date().isoformat(), "saved_at": now.isoformat(timespec="seconds"), "values": values}
        _write(o)
        return o


def drop_pending(keys) -> None:
    """Forget waiting values for these settings (a later change to them was applied at once: the latest wins)."""
    with _lock:
        o = read_pending()
        if not o:
            return
        o["values"] = {k: v for k, v in o["values"].items() if k not in set(keys)}
        _write(o if o["values"] else None)


def cancel() -> bool:
    """Drop the waiting changes. True if there were any."""
    with _lock:
        had = bool(read_pending())
        _write(None)
        return had


def due(cfg: dict, now: datetime, o: dict | None = None) -> bool:
    """Waiting changes apply once the market is closed, or on any later day (the app wasn't running at the close)."""
    o = read_pending() if o is None else o
    return bool(o) and (not is_market_open(cfg, now) or str(o.get("day", "")) < now.date().isoformat())


def apply_if_due(cfg: dict, now: datetime) -> dict | None:
    """Save the waiting changes to the settings if they are due. Returns the values applied, or None."""
    with _lock:
        o = read_pending()
        if not due(cfg, now, o):
            return None
        config.save_settings(**o["values"])
        _write(None)
        return o["values"]


def save(cfg: dict, vals: dict, now: datetime) -> dict:
    """Save new setting values the locked way: what may apply now is saved, the rest waits for the close.
    Returns {"now": values saved, "waiting": values kept for later, "applied": [changes], "held": [changes]}."""
    now_vals, later = split(cfg, vals, now)
    cur = current(cfg)
    applied = [change(k, cur[k], v) for k, v in now_vals.items() if k in cur and not _same(_norm(k, v), cur[k])]
    held = [change(k, cur.get(k), v) for k, v in later.items()]
    if now_vals:
        config.save_settings(**now_vals)
    if applied:
        drop_pending([a["key"] for a in applied])
    if later:
        add_pending(later, now)
    return {"now": now_vals, "waiting": later, "applied": applied, "held": held}


# ---- words for the dashboard --------------------------------------------------------------------------------------
def show(key: str, v) -> str:
    from .paper import LEVEL_NAMES

    if v is None:
        return "—"
    v = _norm(key, v)
    if key == "capital":
        return f"₹{v:,.0f}"
    if key in ("risk_per_trade_pct", "daily_max_loss_pct"):
        return f"{v:g}%"
    if key == "paper_max_cost_r":
        return f"{v * 100:g}% of the planned loss"
    if isinstance(v, bool):
        return "on" if v else "off"
    if key == "paper_levels":
        return ", ".join(LEVEL_NAMES.get(x, x) for x in v) or "none"
    if key in ("paper_stop_after_losses", "paper_max_lots") and v == 0:
        return "off" if key == "paper_stop_after_losses" else "no cap"
    if key in ("paper_protect_rupees", "paper_profit_rupees"):
        return f"₹{v:,.0f} profit" if v else "off"
    return f"{v:g}" if isinstance(v, float) else str(v)


def change(key: str, old, new) -> dict:
    return {"key": key, "label": LABELS.get(key, key), "old": show(key, old), "new": show(key, new)}


def view(cfg: dict) -> dict | None:
    """The waiting changes for the dashboard ({"day", "saved_at", "changes": [...]}), or None."""
    o = read_pending()
    if not o:
        return None
    cur = current(cfg)
    return {"day": o.get("day"), "saved_at": o.get("saved_at"),
            "changes": [change(k, cur.get(k), v) for k, v in o["values"].items() if k in config.SETTING_KEYS]}
