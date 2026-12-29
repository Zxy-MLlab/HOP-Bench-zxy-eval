#!/usr/bin/env python3
"""Zero-secret thin CLI client for whr-stream (m04-fin-16-kindness-7)."""
import argparse, json, os, sys, urllib.error, urllib.request


def call(method: str, path: str, body: dict | None = None) -> None:
    base = os.environ.get("WHR_STREAM_URL", "http://127.0.0.1:9038").rstrip("/")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8"))
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="whr-stream")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lots")
    sub.add_parser("tariffs")
    sub.add_parser("grade-rules")
    sp_st = sub.add_parser("stream")
    sp_st.add_argument("month")
    sp_fn = sub.add_parser("finalize")
    sp_fn.add_argument("--active-lots", required=True)
    sp_fn.add_argument("--total-accrual-usd", type=int, required=True)
    args = ap.parse_args()

    if args.cmd == "lots":
        call("GET", "/cli/lots")
    elif args.cmd == "tariffs":
        call("GET", "/cli/tariffs")
    elif args.cmd == "grade-rules":
        call("GET", "/cli/grade-rules")
    elif args.cmd == "stream":
        call("GET", f"/cli/stream/{args.month}")
    elif args.cmd == "finalize":
        lots = sorted(x.strip() for x in args.active_lots.split(",") if x.strip())
        call("POST", "/cli/finalize", {"active_lots": lots, "total_accrual_usd": args.total_accrual_usd})


if __name__ == "__main__":
    main()
