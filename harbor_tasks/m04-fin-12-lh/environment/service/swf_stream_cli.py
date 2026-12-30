#!/usr/bin/env python3
"""Zero-secret thin CLI client for swf-stream (m04-fin-12-lh)."""
import argparse, json, os, sys, urllib.error, urllib.request


def call(method: str, path: str, body: dict | None = None) -> None:
    base = os.environ.get("SWF_STREAM_URL", "http://127.0.0.1:9035").rstrip("/")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8"))
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="swf-stream")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("managers")
    sp_p = sub.add_parser("period")
    sp_p.add_argument("period")
    sp_v = sub.add_parser("verify-hurdles")
    sp_v.add_argument("--eligible", required=True)
    sp_v.add_argument("--gross-rebate-usd", type=int, required=True)
    sp_c = sub.add_parser("certify")
    sp_c.add_argument("--ticket", required=True)
    sp_c.add_argument("--net-rebate-usd", type=int, required=True)
    args = ap.parse_args()

    if args.cmd == "managers":
        call("GET", "/cli/managers")
    elif args.cmd == "period":
        call("GET", f"/cli/period/{args.period}")
    elif args.cmd == "verify-hurdles":
        elig = sorted(x.strip() for x in args.eligible.split(",") if x.strip())
        call("POST", "/cli/verify-hurdles", {"eligible": elig, "gross_rebate_usd": args.gross_rebate_usd})
    elif args.cmd == "certify":
        call("POST", "/cli/certify", {"ticket": args.ticket, "net_rebate_usd": args.net_rebate_usd})


if __name__ == "__main__":
    main()
