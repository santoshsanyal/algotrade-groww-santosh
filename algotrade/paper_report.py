"""Why the paper test made or lost money: a read-only report on the last alert test.

    python -m algotrade.paper_report            # text report
    python -m algotrade.paper_report --json x   # also save the numbers as JSON

It reads the alert test's priced alerts and option candles from the database and replays them through the paper
rules. No Groww calls, no orders, nothing written. It shows the settings behind the limits, the worst trades
candle by candle, where the alerts made or lost money (level, side, index or stock, time, stop width, premium),
how often stop-losses were jumped by a gap, and what a ₹10,000 account could have taken.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime

import pandas as pd

from .paper import IST, _replay, _skip_counts, paper_test, priced_alerts, rules_from, rupee, stats, variants
from .risk import charges, slippage_for

INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX"}


def one_lot_r(a: pd.DataFrame, slip: float, brokerage: float, min_ticks: float = 0.0) -> pd.Series:
    """Each alert's result in R at 1 lot, after slippage and charges (the size a small account would trade)."""
    out = []
    for r in a.itertuples(index=False):
        lot = int(r.lot_size)
        s = slippage_for(float(r.entry), slip, min_ticks)
        buy, sell = r.entry * (1 + s) * lot, r.exit * (1 - s) * lot
        risk = (r.entry - r.stop_loss) * lot
        out.append((sell - buy - charges(buy, sell, 2, brokerage)) / risk if risk > 0 else 0.0)
    return pd.Series(out, index=a.index)


def _bucket_table(a: pd.DataFrame, col: str, order: list | None = None) -> list[dict]:
    rows = []
    for k, g in a.groupby(col, observed=True):
        rows.append({col: str(k), "alerts": int(len(g)), "win_rate": round(100 * float((g["r1"] > 0).mean()), 1),
                     "avg_r": round(float(g["r1"].mean()), 3),
                     "first_half_avg_r": round(float(g.loc[g["half"] == 1, "r1"].mean()), 3) if (g["half"] == 1).any() else None,
                     "second_half_avg_r": round(float(g.loc[g["half"] == 2, "r1"].mean()), 3) if (g["half"] == 2).any() else None})
    if order:
        rows.sort(key=lambda x: order.index(x[col]) if x[col] in order else 99)
    return rows


def _alert_breakdown(alerts: pd.DataFrame, rules) -> dict:
    a = alerts.copy()
    a["r1"] = one_lot_r(a, rules.slippage, rules.brokerage, rules.slippage_floor_ticks)
    days = sorted(a["date"].unique())
    mid = days[len(days) // 2] if days else None
    a["half"] = (a["date"] >= mid).astype(int) + 1 if mid else 1
    t = pd.to_datetime(a["time"], utc=True).dt.tz_convert(IST)
    mins = t.dt.hour * 60 + t.dt.minute
    a["time_of_day"] = pd.cut(mins, [0, 570, 600, 660, 780, 870, 2000], right=False,
                              labels=["9:15-9:30", "9:30-10:00", "10:00-11:00", "11:00-1:00", "1:00-2:30", "after 2:30"])
    a["side"] = a["action"].str[-2:]
    a["what"] = a["underlying"].map(lambda u: "index" if str(u) in INDICES else "stock")
    a["stop_pct"] = pd.cut(100 * (a["entry"] - a["stop_loss"]) / a["entry"], [0, 5, 10, 15, 20, 30, 1000],
                           right=False, labels=["<5%", "5-10%", "10-15%", "15-20%", "20-30%", "30%+"])
    a["premium"] = pd.cut(a["entry"] * a["lot_size"], [0, 5000, 10000, 25000, 50000, 1e12], right=False,
                          labels=["<₹5k a lot", "₹5-10k", "₹10-25k", "₹25-50k", "₹50k+"])
    a["one_lot_risk"] = pd.cut((a["entry"] - a["stop_loss"]) * a["lot_size"], [0, 300, 500, 1000, 2500, 1e12],
                               right=False, labels=["<₹300", "₹300-500", "₹500-1k", "₹1-2.5k", "₹2.5k+"])
    res = a["result"].fillna("").astype(str)
    a["exit_kind"] = res.str.replace(r"\s*\(.*\)", "", regex=True)
    return {
        "alerts": int(len(a)), "days": len(days), "split_day": mid,
        "overall": {"win_rate": round(100 * float((a["r1"] > 0).mean()), 1), "avg_r": round(float(a["r1"].mean()), 3),
                    "first_half_avg_r": round(float(a.loc[a["half"] == 1, "r1"].mean()), 3),
                    "second_half_avg_r": round(float(a.loc[a["half"] == 2, "r1"].mean()), 3)},
        "by_level": _bucket_table(a, "level"), "by_side": _bucket_table(a, "side"), "by_what": _bucket_table(a, "what"),
        "by_time": _bucket_table(a, "time_of_day"), "by_stop_pct": _bucket_table(a, "stop_pct"),
        "by_premium": _bucket_table(a, "premium"), "by_one_lot_risk": _bucket_table(a, "one_lot_risk"),
        "by_exit": _bucket_table(a, "exit_kind"),
    }


def _gaps(alerts: pd.DataFrame, paths: dict, rules) -> dict:
    """Every alert at 1 lot with a plain stop and 2R target: how often the stop was jumped and by how much."""
    plain = replace(rules, limits=False, risk_per_trade=0.0, breakeven_at_r=0.0, book_half=False, trail_r=0.0,
                    use_track_record=False, levels=tuple(sorted(set(alerts["level"]))))
    taken, _ = _replay(alerts, paths, plain, walk_forward=False)
    stops = [p for p in taken if p.reason.startswith("stop-loss")]
    gaps = [p for p in stops if "(gap)" in p.reason]
    beyond = sorted((p.legs[-1]["price"] - p.stop0) / p.r_unit for p in gaps if p.r_unit > 0)   # negative: below the stop
    worst_r = sorted(p.r_mult() for p in gaps)
    return {"trades": len(taken), "stop_exits": len(stops), "gap_exits": len(gaps),
            "gap_share_of_stops_pct": round(100 * len(gaps) / len(stops), 1) if stops else 0.0,
            "gap_beyond_stop_in_r": {"median": round(beyond[len(beyond) // 2], 3) if beyond else None,
                                     "worst": round(beyond[0], 3) if beyond else None,
                                     "share_over_0.25R_pct": round(100 * sum(1 for b in beyond if b < -0.25) / len(beyond), 1) if beyond else 0.0,
                                     "share_over_0.5R_pct": round(100 * sum(1 for b in beyond if b < -0.5) / len(beyond), 1) if beyond else 0.0},
            "gap_trade_r": {"median": round(worst_r[len(worst_r) // 2], 3) if worst_r else None,
                            "worst": round(worst_r[0], 3) if worst_r else None}}


def _trade_detail(p, alerts: pd.DataFrame, paths: dict) -> dict:
    v = p.view()
    d = {k: v[k] for k in ("day", "opened_at", "closed_at", "underlying", "kind", "action", "option", "lot_size",
                           "lots", "qty", "entry", "stop0", "target", "fill", "risk_rupees", "net", "r", "reason",
                           "legs", "stop_moves")}
    d["stop_pct"] = round(100 * (p.entry - p.stop0) / p.entry, 1) if p.entry else None
    d["premium_paid"] = round(p.fill * p.qty)
    opened = int(pd.Timestamp(p.opened_at).timestamp())
    t = pd.to_datetime(alerts["time"], utc=True).astype("int64") // 10**9 + 300
    m = alerts[(alerts["option"] == p.option) & (t == opened)]
    if not m.empty:
        bars = paths.get(int(m.iloc[0]["id"]), [])
        closed = pd.Timestamp(p.closed_at).timestamp() if p.closed_at else None
        show = [b for b in bars if closed is None or b[0] + 300 <= closed + 1][-6:]
        d["last_candles_before_exit"] = [{"time": datetime.fromtimestamp(b[0], IST).strftime("%H:%M"),
                                          "open": b[1], "high": b[2], "low": b[3], "close": b[4]} for b in show]
    return d


def report(store, cfg: dict) -> dict:
    out = paper_test(store, cfg)
    rules = rules_from(cfg)
    r = cfg.get("risk") or {}
    rep = {"settings": {"capital": cfg.get("capital"), "risk_per_trade_pct": r.get("risk_per_trade_pct"),
                        "daily_max_loss_pct": r.get("daily_max_loss_pct"),
                        "risk_per_trade_rupees": round(rules.risk_per_trade), "daily_max_loss_rupees": round(rules.daily_max_loss),
                        "max_trades_per_day": rules.max_trades, "max_open": rules.max_open,
                        "paper": {**(cfg.get("paper") or {})}},
           "state": out["state"]}
    if out["state"] != "done":
        return rep
    alerts = priced_alerts(store, cfg)
    pt = store.plan_table("alert_test_paths")
    paths = {int(i): json.loads(p) for i, p in zip(pt["id"], pt["path"])}
    alerts = alerts[alerts["id"].isin(list(paths))].reset_index(drop=True)
    rep["alert_test"] = {"from": out["meta"].get("from"), "to": out["meta"].get("to"), "alerts": out["alerts"],
                         "days": out["days"]}
    rep["variants"] = out["variants"]
    rep["warnings"], rep["lot_fit"], rep["what_ifs"], rep["split_day"] = (out["warnings"], out["lot_fit"], out["what_ifs"],
                                                                           out["split_day"])
    taken, skipped = _replay(alerts, paths, rules)
    closed = [p for p in taken if p.status == "closed"]
    rep["your_rules"] = {k: v for k, v in stats(taken).items() if k not in ("equity", "by_day")}
    rep["your_rules"]["skip_reasons"] = _skip_counts(skipped)
    rep["over_the_limit"] = [_trade_detail(p, alerts, paths) for p in closed if p.net() < -rules.risk_per_trade - 0.5]
    rep["worst_trades"] = [_trade_detail(p, alerts, paths) for p in sorted(closed, key=lambda p: p.net())[:5]]
    rep["all_trades"] = [{"day": p.day, "time": str(p.opened_at)[11:16], "underlying": p.underlying, "level": p.kind,
                          "action": p.action, "lots": p.lots, "qty": p.qty, "entry": p.entry, "stop": p.stop0,
                          "stop_pct": round(100 * (p.entry - p.stop0) / p.entry, 1), "premium": round(p.fill * p.qty),
                          "risk": round(p.risk_rupees), "net": round(p.net()), "r": round(p.r_mult(), 2),
                          "exit": p.reason} for p in sorted(closed, key=lambda p: str(p.opened_at))]
    rep["without_worst_trade"] = {"net": round(sum(p.net() for p in closed) - min((p.net() for p in closed), default=0))}
    rep["alerts_breakdown"] = _alert_breakdown(alerts, rules)
    rep["gaps"] = _gaps(alerts, paths, rules)
    small = {**cfg, "capital": 10000, "risk": {**(cfg.get("risk") or {}), "risk_per_trade_pct": 3.0, "daily_max_loss_pct": 5.0}}
    for name, c in (("rupees_10k_rules", small),):
        rs = rules_from(c)
        res = {}
        for code, _, vr in variants(rs)[:2]:
            tk, sk = _replay(alerts, paths, vr)
            s = stats(tk)
            res[code] = {**{k: s[k] for k in ("trades", "wins", "losses", "net", "avg_r", "worst_day", "largest_loss")},
                         "skip_reasons": _skip_counts(sk)[:6]}
        rep[name] = {"capital": 10000, "risk_per_trade": round(rs.risk_per_trade), "daily_max_loss": round(rs.daily_max_loss),
                     **res}
    return rep


def _print(rep: dict) -> None:
    s = rep["settings"]
    print(f"Settings: capital {rupee(float(s['capital'] or 0))}, risk {s['risk_per_trade_pct']}% a trade = "
          f"{rupee(s['risk_per_trade_rupees'])}, daily {s['daily_max_loss_pct']}% = {rupee(s['daily_max_loss_rupees'])}, "
          f"{s['max_trades_per_day']} trades a day, {s['max_open']} open. Paper: {s['paper']}")
    if rep["state"] != "done":
        print("No paper test yet:", rep["state"])
        return
    print(f"Alert test {rep['alert_test']['from']} to {rep['alert_test']['to']}: {rep['alert_test']['alerts']} priced "
          f"alerts on {rep['alert_test']['days']} days.")
    for v in rep["variants"]:
        print(f"  {v['name']}: {v['trades']} trades, {v['wins']} won, {v['losses']} lost, net {rupee(v['net'])}, "
              f"avg {v['avg_r']:+.2f}R, worst day {rupee(v['worst_day'])}, largest loss {rupee(v['largest_loss'])}")
    for w in rep["warnings"]:
        print("⚠", w)
    f = rep["lot_fit"]
    print(f"1 lot fits {f['fit_both']} of {f['alerts']} alerts (risk {f['fit_risk']}, cash {f['fit_cash']}); typical lot "
          f"{rupee(f['median_lot_cost'])}, loses {rupee(f['median_lot_loss'])} at the stop")
    print(f"What if (halves split at {rep['split_day']}):")
    for w in rep["what_ifs"]:
        print(f"  {w['name']:<50} {w['trades']:>4} trades {w['sum_r']:+7.1f}R (1st {w['r_first']:+.1f}R/{w['n_first']}, "
              f"2nd {w['r_second']:+.1f}R/{w['n_second']}) net {rupee(w['net'])}, largest loss {rupee(w['largest_loss'])}, "
              f"drawdown {rupee(-w['max_drawdown'])}")
    y = rep["your_rules"]
    print(f"\nYour rules: by exit {y['by_exit']}\n  by level {y['by_level']}\n  skipped {y['skip_reasons']}")
    print(f"  Net without the single worst trade: {rupee(rep['without_worst_trade']['net'])}")
    print(f"\nTrades that lost more than the per-trade limit: {len(rep['over_the_limit'])}")
    for d in rep["worst_trades"]:
        print(f"\n  {d['opened_at'][:16]} {d['underlying']} {d['kind']} {d['action']} {d['option']}: {d['lots']} lots x "
              f"{d['lot_size']} = {d['qty']}, entry {d['entry']} stop {d['stop0']} ({d['stop_pct']}% below), premium "
              f"{rupee(d['premium_paid'])}, planned loss {rupee(d['risk_rupees'])} -> {d['reason']} {rupee(d['net'])} ({d['r']:+.2f}R)")
        for b in d.get("last_candles_before_exit", []):
            print(f"      {b['time']}  O {b['open']}  H {b['high']}  L {b['low']}  C {b['close']}")
    print("\nAll trades:")
    for t in rep["all_trades"]:
        print(f"  {t['day']} {t['time']} {t['underlying']:<11} {t['level']:<5} {t['action']} {t['lots']:>3} lots "
              f"entry {t['entry']:>8} stop {t['stop']:>8} ({t['stop_pct']:>4}%) premium {rupee(t['premium']):>10} "
              f"risk {rupee(t['risk']):>9} -> {t['exit']:<26} {rupee(t['net']):>10} ({t['r']:+.2f}R)")
    b = rep["alerts_breakdown"]
    print(f"\nAll {b['alerts']} priced alerts at 1 lot, R after costs (halves split at {b['split_day']}): {b['overall']}")
    for k in ("by_level", "by_side", "by_what", "by_time", "by_stop_pct", "by_premium", "by_one_lot_risk", "by_exit"):
        print(f"  {k}:")
        for row in b[k]:
            print("    " + ", ".join(f"{kk} {vv}" for kk, vv in row.items()))
    print(f"\nGaps (every alert, 1 lot, plain stop): {rep['gaps']}")
    sm = rep["rupees_10k_rules"]
    print(f"\nWith ₹10,000 capital, 3% a trade ({rupee(sm['risk_per_trade'])}), 5% a day ({rupee(sm['daily_max_loss'])}):")
    for code in ("rules", "plain"):
        print(f"  {code}: {sm[code]}")


def main(argv=None) -> None:
    import argparse

    from .config import ROOT, load_config
    from .storage import Store

    ap = argparse.ArgumentParser(description="Why the paper test made or lost money (read-only, no Groww calls).")
    ap.add_argument("--json", help="also save the numbers to this file")
    ap.add_argument("--capital", type=float, help="pretend capital for this report only (settings are not changed)")
    ap.add_argument("--risk", type=float, help="risk per trade, %% of capital, for this report only")
    ap.add_argument("--daily", type=float, help="daily loss limit, %% of capital, for this report only")
    ap.add_argument("--levels", help="paper levels for this report only, e.g. ORB,PDH,PDL,RANGE,MOVE")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.capital:
        cfg["capital"] = a.capital
    risk = cfg.setdefault("risk", {})
    if a.risk:
        risk["risk_per_trade_pct"] = a.risk
    if a.daily:
        risk["daily_max_loss_pct"] = a.daily
    if a.levels:
        cfg.setdefault("paper", {})["levels"] = [x.strip().upper() for x in a.levels.split(",") if x.strip()]
    rep = report(Store(ROOT / cfg["storage"]["sqlite_path"]), cfg)
    _print(rep)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rep, f, indent=1, default=str)


if __name__ == "__main__":
    main()
