"""Check which Groww API features your account can use, in plain words.
Run:  python -m algotrade.check_access"""
from __future__ import annotations


def main() -> None:
    from .health import run_checks

    icon = {"ok": "OK  ", "warn": "NOTE", "fail": "FAIL"}
    rows = run_checks()
    width = max(len(r["name"]) for r in rows)
    for r in rows:
        print(f"{icon[r['status']]}  {r['name']:<{width}}  {r['detail']}")
        if r["fix"] and r["status"] != "ok":
            print(f"      {'':<{width}}  -> {r['fix']}")
    print("\nAll good." if all(r["status"] != "fail" for r in rows) else "\nFix the FAIL lines above first.")


if __name__ == "__main__":
    main()
