#!/usr/bin/env python3
"""Zero-secret thin CLI client for sn-archive (m04-fin-10-fyzev)."""
import argparse, json, os, sys, urllib.error, urllib.request


def call(method: str, path: str, body: dict | None = None) -> None:
    base = os.environ.get("SN_ARCHIVE_URL", "http://127.0.0.1:9033").rstrip("/")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8"))
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="sn-archive")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("catalog")
    sub.add_parser("fx-fixes")
    sp_st = sub.add_parser("stream")
    sp_st.add_argument("batch")
    sp_se = sub.add_parser("seal")
    sp_se.add_argument("--active-notes", required=True)
    sp_se.add_argument("--total-coupon-usd", type=int, required=True)
    args = ap.parse_args()

    if args.cmd == "catalog":
        call("GET", "/cli/catalog")
    elif args.cmd == "fx-fixes":
        call("GET", "/cli/fx-fixes")
    elif args.cmd == "stream":
        call("GET", f"/cli/stream/{args.batch}")
    elif args.cmd == "seal":
        notes = sorted(x.strip() for x in args.active_notes.split(",") if x.strip())
        call("POST", "/cli/seal", {"active_notes": notes, "total_coupon_usd": args.total_coupon_usd})


if __name__ == "__main__":
    main()
