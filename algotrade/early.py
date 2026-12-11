"""Early mover score (guidance only; nothing here places orders).

Nobody can know in advance that a stock will be the day's big gainer. What can be measured is whether a stock is
showing the signs that big intraday moves usually start with, early in the session, before it is up 5-10%.
The score (0-100) adds up these signs, each worth a set number of points:

  volume    25  traded volume so far vs its usual pace at this time of day (2-3x normal = a stock "in play")
  vs NIFTY  15  how far it is beating (or trailing) NIFTY today
  VWAP      15  holding above VWAP (below, for a fall), and for how much of the session
  breakout  15  beyond the opening range (9:15-9:30), yesterday's high/low, or its 20-day high/low
  gap       10  opened with a gap in the same direction and is holding it (news usually shows up as a gap)
  futures   10  futures open interest rising with the price (fresh buying / selling) or falling (covering)
  sector     5  its sector peers moving the same way
  squeeze    5  it was coiled tight before today (narrow range, Bollinger squeeze) and is now breaking out

A part that has no data (no futures, no listed peers, no volume history) is left out and the others are scaled to
100, so the score is comparable between stocks. The direction is the side of yesterday's close the stock is on.

What it is good for (tested on 60 past days, Sep-Dec 2026, all F&O stocks, half the days held back): it picks
out the stocks that are "in play", the ones likely to end the day with a big move. What it can NOT do is say which
way they go next: flagged stocks kept going in the same direction only about half the time, and no part of the
score, nor any reweighting, did better on the held-back days. So treat it as a list to watch, not a buy or sell
signal. One steady pattern: a mover that has fallen back through VWAP ("lost VWAP") kept going less often than
one holding it, so the live view marks it.

The same functions score the live market (algotrade.early_live) and past days (algotrade.backtest_early), so the
backtest measures exactly what you see live. Not in the score: news (Groww has no news feed; a gap stands in for
it) and option IV (Groww keeps no past IV to test it on); the live view shows the IV change as a note.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

WEIGHTS = {"volume": 25, "vs_nifty": 15, "vwap": 15, "breakout": 15, "gap": 10, "oi": 10, "sector": 5, "squeeze": 5}
FLAG_SCORE = 70            # "Early mover": score at or above this ...
FLAG_MIN_MOVE = 1.0        # ... while already this % away from yesterday's close ...
FLAG_MAX_MOVE = 6.0        # ... but not yet further than this (after that it is no longer early)
SHOW_SCORE = 40            # the Early movers list shows scores from here up
BARS_PER_DAY = 75          # 5-minute candles from 9:15 to 15:30
VOL_HISTORY_DAYS = 10      # sessions used for the usual volume pace
MIN_PEERS = 2

# Cumulative share of a day's volume traded by the end of each 5-minute candle (9:20, 9:25 ... 15:30), typical of
# NSE F&O stocks. Used only when a stock has no recent 5-minute history to measure its own pace from.
_SHAPE = np.r_[3.2, 2.1, 1.8, 1.6, 1.5, 1.4, np.linspace(1.35, 1.05, 18), np.full(27, 1.0), np.linspace(1.0, 1.3, 18),
               1.6, 1.9, 2.4, 3.0, 3.6, 4.0][:BARS_PER_DAY]
DEFAULT_PROFILE = np.cumsum(_SHAPE) / _SHAPE.sum()

# Sector peer groups for NSE F&O stocks (Groww's API has no sector data). A stock missing here simply gets no
# sector points. Groups are coarse on purpose, so most stocks have several peers.
_GROUPS = {
    "Private banks": "AXISBANK HDFCBANK ICICIBANK KOTAKBANK INDUSINDBK IDFCFIRSTB FEDERALBNK BANDHANBNK AUBANK RBLBANK "
                     "YESBANK CUB KARURVYSYA UJJIVANSFB",
    "PSU banks": "SBIN BANKBARODA BANKINDIA CANBK PNB UNIONBANK INDIANB MAHABANK",
    "NBFC": "BAJFINANCE BAJAJFINSV CHOLAFIN SHRIRAMFIN MUTHOOTFIN MANAPPURAM LICHSGFIN PNBHOUSING SBICARD LTF ABCAPITAL "
            "JIOFIN POONAWALLA",
    "PSU finance": "PFC RECLTD IRFC IREDA HUDCO",
    "Capital markets": "BSE MCX CDSL CAMS KFINTECH ANGELONE MOTILALOFS 360ONE ANANDRATHI HDFCAMC NAM-INDIA NUVAMA IEX",
    "Insurance": "HDFCLIFE SBILIFE ICICIGI ICICILIFE ICICIPRULI LICI MFSL",
    "IT": "INFY TCS HCLTECH WIPRO TECHM LTM LTIM MPHASIS COFORGE PERSISTENT KPITTECH TATAELXSI OFSS SAGILITY TATATECH "
          "CYIENT",
    "Internet": "ETERNAL SWIGGY NYKAA PAYTM POLICYBZR DELHIVERY NAUKRI",
    "Auto": "MARUTI M&M TMPV TATAMOTORS BAJAJ-AUTO HEROMOTOCO EICHERMOT TVSMOTOR ASHOKLEY HYUNDAI FORCEMOT ATHERENERG",
    "Auto parts": "BOSCHLTD MOTHERSON BHARATFORG SONACOMS TIINDIA UNOMINDA EXIDEIND",
    "Pharma": "SUNPHARMA DRREDDY CIPLA DIVISLAB LUPIN AUROPHARMA BIOCON GLENMARK TORNTPHARM ZYDUSLIFE ALKEM MANKIND "
              "LAURUSLABS ACUTAAS GRANULES",
    "Hospitals": "APOLLOHOSP MAXHEALTH FORTIS",
    "FMCG": "HINDUNILVR ITC NESTLEIND BRITANNIA DABUR MARICO COLPAL GODREJCP TATACONSUM PATANJALI VBL UNITDSPR RADICO "
            "GODFRYPHLP",
    "Retail": "TRENT DMART TITAN KALYANKJIL PAGEIND JUBLFOOD VMM",
    "Consumer durables": "HAVELLS VOLTAS BLUESTARCO CROMPTON",
    "Electronics (EMS)": "DIXON AMBER PGEL KAYNES SYRMA",
    "Oil & gas": "RELIANCE ONGC OIL BPCL IOC HINDPETRO GAIL PETRONET",
    "Power": "NTPC POWERGRID TATAPOWER JSWENERGY NHPC TORNTPOWER SJVN",
    "Adani group": "ADANIENT ADANIPORTS ADANIPOWER ADANIGREEN ADANIENSOL",
    "Power equipment": "SUZLON INOXWIND WAAREEENER PREMIERENE ENRIN GVT&D POWERINDIA CGPOWER",
    "Capital goods": "ABB SIEMENS BHEL CUMMINSIND LT",
    "Cables & pipes": "KEI POLYCAB APARINDS ASTRAL SUPREMEIND",
    "Defence": "HAL BEL BDL MAZDOCK COCHINSHIP DATAPATTNS SOLARINDS",
    "Metals & mining": "TATASTEEL JSWSTEEL JINDALSTEL SAIL HINDALCO VEDL NATIONALUM HINDZINC NMDC COALINDIA APLAPOLLO",
    "Cement": "ULTRACEMCO AMBUJACEM SHREECEM GRASIM DALBHARAT",
    "Realty": "DLF LODHA GODREJPROP OBEROIRLTY PRESTIGE PHOENIXLTD",
    "Telecom": "BHARTIARTL IDEA INDUSTOWER",
    "Chemicals & agro": "SRF PIDILITIND ASIANPAINT NAVINFLUOR PIIND UPL COROMANDEL",
    "Rail & PSU infra": "RVNL CONCOR NBCC IRCTC",
    "Travel": "INDIGO INDHOTEL GMRAIRPORT",
}
SECTORS = {s: g for g, names in _GROUPS.items() for s in names.split()}


def peers_of(symbol: str) -> list[str]:
    g = SECTORS.get(symbol)
    return [s for s, gg in SECTORS.items() if gg == g and s != symbol] if g else []


def sector_moves(changes: dict[str, float]) -> dict[str, tuple[float | None, int, str | None]]:
    """For every symbol: (average % change of its sector peers, excluding itself; number of peers with a price;
    sector name). `changes` maps symbol -> % change from yesterday's close."""
    by_group: dict[str, list[tuple[str, float]]] = {}
    for s, c in changes.items():
        g = SECTORS.get(s)
        if g and c is not None and math.isfinite(c):
            by_group.setdefault(g, []).append((s, float(c)))
    out = {}
    for s in changes:
        g = SECTORS.get(s)
        peers = [c for p, c in by_group.get(g, []) if p != s] if g else []
        out[s] = (float(np.mean(peers)) if peers else None, len(peers), g)
    return out


# ---- what is known before the session --------------------------------------------------------------------
@dataclass
class Context:
    prev_close: float
    prev_high: float
    prev_low: float
    high20: float | None = None        # highest high / lowest low of the 20 sessions before today
    low20: float | None = None
    squeeze: bool | None = None        # None = not enough daily history to tell
    squeeze_why: str = ""
    vol_curve: np.ndarray | None = None    # usual cumulative volume at the end of each 5-minute candle
    vol_basis: str = ""                # "own" (its last sessions) or "profile" (average daily volume x typical shape)


def bar_index(times) -> np.ndarray:
    """5-minute candle number in the session (0 = 9:15-9:20 ... 74 = 15:25-15:30) from candle start times."""
    t = pd.DatetimeIndex(times)
    return ((t.hour * 60 + t.minute - (9 * 60 + 15)) // 5).to_numpy()


def volume_curve(hist5: pd.DataFrame | None, sessions: int = VOL_HISTORY_DAYS) -> np.ndarray | None:
    """The usual cumulative volume by candle number: the median over the last `sessions` sessions in hist5
    (5-minute candles with time and volume). None if fewer than 3 full-enough sessions."""
    if hist5 is None or hist5.empty or "volume" not in hist5:
        return None
    df = hist5.dropna(subset=["volume"])
    if df.empty:
        return None
    t = pd.DatetimeIndex(df["time"])
    days = sorted(set(t.date))[-sessions:]
    rows = []
    idx_all = bar_index(t)
    dates = np.array(t.date)
    vols = df["volume"].to_numpy(float)
    for d in days:
        m = dates == d
        cur = day_curve(idx_all[m], vols[m])
        if cur is not None:
            rows.append(cur)
    if len(rows) < 3:
        return None
    return np.median(np.vstack(rows), axis=0)


def day_curve(idx, v) -> np.ndarray | None:
    """One session's cumulative volume by candle number (None if the session is too incomplete to use)."""
    idx, v = np.asarray(idx), np.nan_to_num(np.asarray(v, float))
    ok = (idx >= 0) & (idx < BARS_PER_DAY)
    if ok.sum() < 30 or v[ok].sum() <= 0:
        return None
    per = np.zeros(BARS_PER_DAY)
    np.add.at(per, idx[ok], v[ok])
    return np.cumsum(per)


def day_context(daily: pd.DataFrame, hist5: pd.DataFrame | None = None, prev_close: float | None = None,
                curve: np.ndarray | None = None) -> Context | None:
    """Context for today from daily candles that END BEFORE today (time, open, high, low, close, volume) and the
    last sessions' 5-minute candles (for the usual volume pace; or pass the ready `curve`)."""
    d = daily.dropna(subset=["close"]) if daily is not None and not daily.empty else pd.DataFrame()
    if d.empty:
        if hist5 is None or hist5.empty:
            return None
        t = pd.DatetimeIndex(hist5["time"])
        last = hist5[np.array(t.date) == max(t.date)]
        pc = prev_close or float(last["close"].iloc[-1])
        ctx = Context(pc, float(last["high"].max()), float(last["low"].min()))
    else:
        ctx = Context(float(prev_close or d["close"].iloc[-1]), float(d["high"].iloc[-1]), float(d["low"].iloc[-1]))
        last20 = d.tail(20)
        if len(last20) >= 10:
            ctx.high20, ctx.low20 = float(last20["high"].max()), float(last20["low"].min())
        ctx.squeeze, ctx.squeeze_why = _squeeze(d)
    curve = curve if curve is not None else volume_curve(hist5)
    if curve is not None and curve[-1] > 0:
        ctx.vol_curve, ctx.vol_basis = curve, "own"
    elif not d.empty and "volume" in d and d["volume"].tail(20).notna().sum() >= 5:
        avg = float(d["volume"].tail(20).mean())
        if avg > 0:
            ctx.vol_curve, ctx.vol_basis = avg * DEFAULT_PROFILE, "profile"
    return ctx


def daily_from_5m(daily: pd.DataFrame, hist5: pd.DataFrame | None) -> pd.DataFrame:
    """The daily chart with any later sessions that only the 5-minute candles have (e.g. yesterday, when the
    daily chart was last saved the day before) added as daily candles."""
    if hist5 is None or hist5.empty:
        return daily
    t = pd.DatetimeIndex(hist5["time"])
    dates = np.array(t.date)
    last = pd.Timestamp(daily["time"].iloc[-1]).date() if daily is not None and not daily.empty else None
    extra = []
    for d in sorted(set(dates)):
        if last is not None and d <= last:
            continue
        g = hist5[dates == d]
        extra.append({"time": pd.Timestamp(d, tz="Asia/Kolkata"), "open": float(g["open"].iloc[0]),
                      "high": float(g["high"].max()), "low": float(g["low"].min()), "close": float(g["close"].iloc[-1]),
                      "volume": float(pd.to_numeric(g["volume"], errors="coerce").sum())})
    if not extra:
        return daily
    add = pd.DataFrame(extra)
    if daily is None or daily.empty:
        return add
    if pd.DatetimeIndex(daily["time"]).tz is None:
        add["time"] = add["time"].dt.tz_localize(None)
    return pd.concat([daily[["time", "open", "high", "low", "close", "volume"]], add], ignore_index=True)


def _squeeze(d: pd.DataFrame) -> tuple[bool | None, str]:
    """Coiled before today: yesterday was the narrowest range of the last 7 days (NR7), an inside day, or the
    20-day Bollinger band width is in its lowest fifth of the last 120 sessions."""
    if len(d) < 25:
        return None, ""
    h, lo, c = (d[k].to_numpy(float) for k in ("high", "low", "close"))
    rng = h - lo
    why = []
    if len(rng) >= 7 and rng[-1] <= rng[-7:].min() + 1e-9:
        why.append("narrowest range of 7 days yesterday (NR7)")
    if h[-1] <= h[-2] and lo[-1] >= lo[-2]:
        why.append("inside day yesterday")
    s = pd.Series(c)
    m, sd = s.rolling(20).mean(), s.rolling(20).std()
    width = (4 * sd / m).dropna().tail(120)
    if len(width) >= 40 and width.iloc[-1] <= width.quantile(0.2):
        why.append("Bollinger squeeze (bands at their tightest in months)")
    return bool(why), "; ".join(why)


# ---- the score -------------------------------------------------------------------------------------------
def _clip01(x: float) -> float:
    return 0.0 if not math.isfinite(x) else min(1.0, max(0.0, x))


def score(ctx: Context, o, h, l, c, v, idx=None, nifty_chg: float | None = None, oi_chg: float | None = None,
          sector_chg: float | None = None, n_peers: int = 0, sector: str | None = None) -> dict:
    """Score today's session so far. o/h/l/c/v: today's COMPLETED 5-minute candles in order (arrays); idx: their
    candle numbers (default 0, 1, 2 ...). nifty_chg: NIFTY's % change from yesterday's close at the same moment.
    oi_chg: % change of futures open interest since yesterday's close. sector_chg / n_peers: peers' average %
    change. Returns score 0-100, direction, the points of each part and a plain-English reason for each."""
    o, h, l, c = (np.asarray(x, float) for x in (o, h, l, c))
    v = np.nan_to_num(np.asarray(v, float)) if v is not None else np.zeros(len(c))
    n = len(c)
    out = {"score": 0, "dir": None, "chg": None, "parts": {}, "why": [], "rvol": None, "vwap": None, "vwap_side": None}
    if n == 0 or not ctx or not ctx.prev_close:
        return out
    P, C, O = ctx.prev_close, float(c[-1]), float(o[0])
    m = (C / P - 1) * 100
    d = 1 if m >= 0 else -1
    up = d > 0
    out.update(chg=round(m, 2), dir="UP" if up else "DOWN")
    f: dict[str, float] = {}
    why: list[tuple[str, float, str]] = []      # (part, fraction, text)

    # volume pace
    if ctx.vol_curve is not None:
        k = int(idx[-1]) if idx is not None and len(idx) else n - 1
        k = min(max(k, 0), BARS_PER_DAY - 1)
        exp = float(ctx.vol_curve[k])
        if exp > 0 and v.sum() > 0:
            rv = float(v.sum()) / exp
            out["rvol"] = round(rv, 2)
            f["volume"] = _clip01((rv - 1) / 2)
            why.append(("volume", f["volume"], f"volume {rv:.1f}× its usual pace for this time"))
        elif exp > 0:
            f["volume"] = 0.0

    # vs NIFTY
    rs = d * (m - (nifty_chg or 0.0))
    f["vs_nifty"] = _clip01((rs - 0.5) / 2.5)
    why.append(("vs_nifty", f["vs_nifty"], f"{'beating' if up else 'trailing'} NIFTY by {abs(m - (nifty_chg or 0)):.1f}%"
                if nifty_chg is not None else f"{m:+.1f}% today"))

    # VWAP
    tp = (h + l + c) / 3
    cv = np.cumsum(v)
    if cv[-1] > 0:
        run = np.cumsum(tp * v) / np.where(cv > 0, cv, 1)
        first = int(np.argmax(cv > 0))
        run[:first] = run[first]               # before the first traded volume: the first VWAP value
    else:
        run = np.cumsum(tp) / np.arange(1, n + 1)
    vw = float(run[-1])
    out["vwap"] = round(vw, 2)
    dist = d * (C / vw - 1) * 100
    # lost = back on the wrong side of VWAP for its move. Only from the 9:35-9:40 candle on: before that VWAP is a
    # few candles old, and on past days it made no difference then.
    last_bar = int(idx[-1]) if idx is not None and len(idx) else n - 1
    out["vwap_side"] = ("holding" if dist > 0 else "lost") if last_bar >= 4 else None
    frac = float(np.mean(d * (c - run) > 0))
    f["vwap"] = (0.5 * _clip01(dist / 1.0) + 0.5 * frac) if dist > 0 else 0.0
    why.append(("vwap", f["vwap"], f"{'above' if up else 'below'} VWAP ({abs(dist):.1f}% away, "
                                     f"{frac * 100:.0f}% of candles)" if dist > 0 else
                f"{'below' if up else 'above'} VWAP"))

    # breakouts
    b, btxt = 0.0, []
    first = idx is None or (len(idx) and int(idx[0]) == 0)
    if n >= 4 and first:
        orh, orl = float(h[:3].max()), float(l[:3].min())
        if (C > orh) if up else (C < orl):
            b += 0.4
            btxt.append(f"{'above' if up else 'below'} the opening range")
    if (C > ctx.prev_high) if up else (C < ctx.prev_low):
        b += 0.3
        btxt.append(f"{'above' if up else 'below'} yesterday's {'high' if up else 'low'}")
    lvl = ctx.high20 if up else ctx.low20
    if lvl and ((C > lvl) if up else (C < lvl)):
        b += 0.3
        btxt.append(f"at a 20-day {'high' if up else 'low'}")
    f["breakout"] = _clip01(b)
    why.append(("breakout", f["breakout"], ", ".join(btxt) if btxt else "no breakout yet"))

    # gap
    g = d * (O / P - 1) * 100
    if g > 0.25:
        hold = d * (C - O) >= 0
        f["gap"] = _clip01(g / 2) * (1.0 if hold else 0.5)
        why.append(("gap", f["gap"], f"gapped {'up' if up else 'down'} {g:.1f}%" + (" and held" if hold else ", partly filled")))
    else:
        f["gap"] = 0.0

    # futures open interest
    if oi_chg is not None and math.isfinite(oi_chg):
        if oi_chg > 0:
            f["oi"] = _clip01(oi_chg / 6)
            txt = f"futures OI {oi_chg:+.1f}%: {'fresh buying (long buildup)' if up else 'fresh selling (short buildup)'}"
        else:
            f["oi"] = 0.4 * _clip01(-oi_chg / 6)
            txt = f"futures OI {oi_chg:+.1f}%: {'short covering' if up else 'long unwinding'}"
        why.append(("oi", f["oi"], txt))

    # sector
    if sector_chg is not None and n_peers >= MIN_PEERS:
        f["sector"] = _clip01(d * sector_chg / 1.5)
        why.append(("sector", f["sector"], f"{sector or 'sector'} peers {sector_chg:+.1f}%"))

    # squeeze before today
    if ctx.squeeze is not None:
        broke = (C > ctx.prev_high) if up else (C < ctx.prev_low)
        f["squeeze"] = (1.0 if broke else 0.3) if ctx.squeeze else 0.0
        if ctx.squeeze:
            why.append(("squeeze", f["squeeze"], "coiled before today: " + ctx.squeeze_why))

    wsum = sum(WEIGHTS[k] for k in f)
    pts = {k: round(WEIGHTS[k] * x * 100 / wsum, 1) for k, x in f.items()}
    out["score"] = int(round(sum(pts.values())))
    out["parts"] = pts
    out["why"] = [t for k, x, t in sorted(why, key=lambda w: -WEIGHTS[w[0]] * w[1]) if x > 0]
    return out


def is_flag(r: dict) -> bool:
    """An "Early mover": a high score while the stock has moved enough to matter but not so far it is late."""
    chg = r.get("chg")
    return bool(r.get("score", 0) >= FLAG_SCORE and chg is not None and FLAG_MIN_MOVE <= abs(chg) <= FLAG_MAX_MOVE)


def oi_change(fut: pd.DataFrame | list[pd.DataFrame], prev_day, at, minutes: int = 5) -> float | None:
    """% change of futures open interest from the last candle of `prev_day` to the last `minutes`-minute candle
    that ends at or before `at` (a tz-aware time). Several contracts (near and next month) are added together, so
    the monthly rollover doesn't look like positions being closed."""
    frames = fut if isinstance(fut, list) else [fut]
    before = now = 0.0
    used = 0
    for f in frames:
        if f is None or f.empty or "oi" not in f:
            continue
        x = f.dropna(subset=["oi"])
        x = x[x["oi"] > 0]
        if x.empty:
            continue
        t = pd.DatetimeIndex(x["time"])
        prev = x[np.array(t.date) == prev_day]
        cur = x[(np.array(t.date) == at.date()) & (t + pd.Timedelta(minutes=minutes) <= at)]
        if prev.empty or cur.empty:
            continue
        before += float(prev["oi"].iloc[-1])
        now += float(cur["oi"].iloc[-1])
        used += 1
    if not used or before <= 0:
        return None
    return round((now / before - 1) * 100, 2)
