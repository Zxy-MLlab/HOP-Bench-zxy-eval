#!/usr/bin/env python3
"""Zero-secret thin CLI client for bio-stream (m04-med-05-fyzev)."""
import argparse, json, os, sys, urllib.error, urllib.request


def call(method: str, path: str, body: dict | None = None) -> None:
    base = os.environ.get("BIO_STREAM_URL", "http://127.0.0.1:9040").rstrip("/")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8"))
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(prog="bio-stream")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("freezers")
    sub.add_parser("stability")
    sub.add_parser("policy")
    sp_w = sub.add_parser("window")
    sp_w.add_argument("window_id")
    sp_c = sub.add_parser("certify")
    sp_c.add_argument("--viable-freezers", required=True)
    sp_c.add_argument("--total-degradation-index", type=int, required=True)
    args = ap.parse_args()

    if args.cmd == "freezers":
        call("GET", "/cli/freezers")
    elif args.cmd == "stability":
        call("GET", "/cli/stability")
    elif args.cmd == "policy":
        call("GET", "/cli/policy")
    elif args.cmd == "window":
        call("GET", f"/cli/window/{args.window_id}")
    elif args.cmd == "certify":
        units = sorted(x.strip() for x in args.viable_freezers.split(",") if x.strip())
        call("POST", "/cli/certify", {"viable_freezers": units, "total_degradation_index": args.total_degradation_index})


if __name__ == "__main__":
    main()
