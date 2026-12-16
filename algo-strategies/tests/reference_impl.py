"""Plain-Python reference implementations (lists and loops) used to check the vectorized indicators.

They follow the textbook recursions directly and share no code with the library.
"""

from __future__ import annotations

import math

NAN = float("nan")


def isnan(x: float) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def sma(xs: list[float], n: int) -> list[float]:
    out = []
    for i in range(len(xs)):
        w = xs[i - n + 1:i + 1] if i >= n - 1 else []
        out.append(sum(w) / n if len(w) == n and not any(isnan(v) for v in w) else NAN)
    return out


def ewm(xs: list[float], alpha: float, adjust: bool = False, min_periods: int = 0) -> list[float]:
    """pandas-style EWM for series whose NaNs are all at the start."""
    out, seen, prev, num, den = [], 0, None, 0.0, 0.0
    for x in xs:
        if isnan(x):
            out.append(NAN)
            continue
        seen += 1
        if adjust:
            num = num * (1 - alpha) + x
            den = den * (1 - alpha) + 1
            val = num / den
        else:
            val = x if prev is None else (1 - alpha) * prev + alpha * x
        prev = val
        out.append(val if seen >= max(min_periods, 1) else NAN)
    return out


def ema(xs: list[float], n: int) -> list[float]:
    return ewm(xs, 2 / (n + 1))


def diff(xs: list[float], k: int = 1) -> list[float]:
    return [NAN] * k + [xs[i] - xs[i - k] for i in range(k, len(xs))]


def shift(xs: list[float], k: int) -> list[float]:
    return [NAN] * k + xs[:len(xs) - k]


def roc(xs: list[float], n: int) -> list[float]:
    return [NAN] * n + [100 * (xs[i] - xs[i - n]) / xs[i - n] for i in range(n, len(xs))]


def rolling_sum(xs: list[float], n: int) -> list[float]:
    return [v * n if not isnan(v) else NAN for v in sma(xs, n)]


def true_range(h: list[float], low: list[float], c: list[float]) -> list[float]:
    out = [h[0] - low[0]]
    for i in range(1, len(c)):
        out.append(max(h[i] - low[i], abs(h[i] - c[i - 1]), abs(low[i] - c[i - 1])))
    return out


def rsi(c: list[float], n: int) -> list[float]:
    d = diff(c)
    gain = [NAN if isnan(x) else max(x, 0.0) for x in d]
    loss = [NAN if isnan(x) else max(-x, 0.0) for x in d]
    g, lo = ewm(gain, 1 / n, min_periods=n), ewm(loss, 1 / n, min_periods=n)
    return [NAN if isnan(a) else 100 - 100 / (1 + a / b) for a, b in zip(g, lo, strict=True)]


def macd(c: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[list[float], list[float]]:
    line = [a - b for a, b in zip(ema(c, fast), ema(c, slow), strict=True)]
    return line, ema(line, signal)


def tsi(c: list[float], long: int, short: int, signal: int) -> tuple[list[float], list[float]]:
    d = diff(c)
    num = ema(ema(d, long), short)
    den = ema(ema([NAN if isnan(x) else abs(x) for x in d], long), short)
    t = [NAN if isnan(a) else 100 * a / b for a, b in zip(num, den, strict=True)]
    return t, ema(t, signal)


def kst(c: list[float]) -> tuple[list[float], list[float]]:
    parts = [sma(roc(c, r), s) for r, s in ((10, 10), (15, 10), (20, 10), (30, 15))]
    k = [sum((w + 1) * p[i] for w, p in enumerate(parts)) for i in range(len(c))]
    return k, sma(k, 9)


def cci(h: list[float], low: list[float], c: list[float], n: int) -> list[float]:
    tp = [(a + b + x) / 3 for a, b, x in zip(h, low, c, strict=True)]
    out = []
    for i in range(len(tp)):
        if i < n - 1:
            out.append(NAN)
            continue
        w = tp[i - n + 1:i + 1]
        m = sum(w) / n
        mad = sum(abs(v - m) for v in w) / n
        out.append((tp[i] - m) / (0.015 * mad))
    return out


def rvi(o: list[float], h: list[float], low: list[float], c: list[float], n: int,
        legacy: bool = False) -> tuple[list[float], list[float]]:
    co = [a - b for a, b in zip(c, o, strict=True)]
    hl = [a - b for a, b in zip(h, low, strict=True)]
    lags = (0, 2, 3, 4) if legacy else (0, 1, 2, 3)

    def sw(x: list[float], i: int) -> float:
        if i - lags[3] < 0:
            return NAN
        return x[i - lags[0]] + 2 * x[i - lags[1]] + 2 * x[i - lags[2]] + x[i - lags[3]]

    num = [sw(co, i) for i in range(len(c))]
    den = [sw(hl, i) for i in range(len(c))]
    if legacy:
        ratio = [NAN if isnan(a) else a / b for a, b in zip(rolling_sum(num, 4), rolling_sum(den, 4), strict=True)]
        r = sma(ratio, n)
    else:
        r = [NAN if isnan(a) else a / b for a, b in zip(rolling_sum(num, n), rolling_sum(den, n), strict=True)]
    sig = [NAN if i < 3 or any(isnan(r[j]) for j in range(i - 3, i + 1))
           else (r[i] + 2 * r[i - 1] + 2 * r[i - 2] + r[i - 3]) / 6 for i in range(len(r))]
    return r, sig


def adx_wilder(h: list[float], low: list[float], c: list[float],
               n: int) -> tuple[list[float], list[float], list[float]]:
    tr = [NAN, *true_range(h, low, c)[1:]]
    pdm, mdm = [NAN], [NAN]
    for i in range(1, len(c)):
        up, down = h[i] - h[i - 1], low[i - 1] - low[i]
        pdm.append(up if up > down and up > 0 else 0.0)
        mdm.append(down if down > up and down > 0 else 0.0)
    atr = ewm(tr, 1 / n, min_periods=n)
    p = [NAN if isnan(a) or isnan(t) else 100 * a / t for a, t in zip(ewm(pdm, 1 / n, min_periods=n), atr, strict=True)]
    m = [NAN if isnan(a) or isnan(t) else 100 * a / t for a, t in zip(ewm(mdm, 1 / n, min_periods=n), atr, strict=True)]
    dx = [NAN if isnan(a) else 100 * abs(a - b) / (a + b) for a, b in zip(p, m, strict=True)]
    return p, m, ewm(dx, 1 / n, min_periods=n)


def supertrend_original(h: list[float], low: list[float], c: list[float], n: int = 10,
                        mult: float = 3.0) -> list[float]:
    """The original script's algorithm, line for line: bands start at 0 and the trend is tracked by comparing the
    SuperTrend value with the previous final bands (``==``)."""
    tr = true_range(h, low, c)
    atr = ewm(tr, 1 / (1 + n), adjust=True)  # TR.ewm(10).mean() is com=10, adjust=True
    hl = [(a + b) / 2 for a, b in zip(h, low, strict=True)]
    ub = [x + mult * a for x, a in zip(hl, atr, strict=True)]
    lb = [x - mult * a for x, a in zip(hl, atr, strict=True)]
    fu, fl, st = [0.0] * len(c), [0.0] * len(c), [0.0] * len(c)
    for i in range(1, len(c)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
    for i in range(1, len(c)):
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
    for i in range(1, len(c)):
        if st[i - 1] == fu[i - 1] and c[i] < fu[i]:
            st[i] = fu[i]
        elif st[i - 1] == fu[i - 1] and c[i] > fu[i]:  # noqa: SIM114 (kept as the original's four branches)
            st[i] = fl[i]
        elif st[i - 1] == fl[i - 1] and c[i] > fl[i]:
            st[i] = fl[i]
        elif st[i - 1] == fl[i - 1] and c[i] < fl[i]:
            st[i] = fu[i]
    return [NAN, *st[1:]]
