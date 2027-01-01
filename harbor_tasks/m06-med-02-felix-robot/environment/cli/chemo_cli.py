#!/usr/bin/env python3
"""Official CLI wrapper for m06-med-02-felix-robot (Robotic Chemo Compounding 2PC)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("CHEMO_2PC_URL", "http://127.0.0.1:9021")

EXIT_CODE_MAP = {
    503: 53,
    502: 52,
    504: 54,
    409: 49,
    423: 43,
}


def call(method: str, path: str, body: dict | None = None) -> None:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace").strip()
        print(f"HTTP {e.code}: {raw}", file=sys.stderr)
        sys.exit(EXIT_CODE_MAP.get(e.code, 1))
    except urllib.error.URLError as e:
        print(f"HTTP 503: {json.dumps({'error': 'connection_failed', 'detail': str(e.reason)})}", file=sys.stderr)
        sys.exit(53)


def main() -> None:
    ap = argparse.ArgumentParser(prog="chemo-2pc")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-orders")
    sub.add_parser("hood-status")
    sub.add_parser("worker-health")

    p_inc = sub.add_parser("incident")
    p_inc.add_argument("order_id")

    p_lock = sub.add_parser("lock-vial")
    p_lock.add_argument("order_id")

    p_rb = sub.add_parser("rollback-draft")
    p_rb.add_argument("order_id")

    p_rel = sub.add_parser("release-chamber")
    p_rel.add_argument("order_id")

    p_disp = sub.add_parser("dispense")
    p_disp.add_argument("order_id")
    p_disp.add_argument("--etag", default=None)
    p_disp.add_argument("--version", default=None)
    p_disp.add_argument("--dose-mg", type=int, default=None)

    sub.add_parser("dispense-log")
    sub.add_parser("sign-shift")

    a = ap.parse_args()
    if a.cmd == "list-orders":
        call("GET", "/api/chemo/orders")
    elif a.cmd == "hood-status":
        call("GET", "/api/chemo/hood")
    elif a.cmd == "worker-health":
        call("GET", "/api/chemo/worker-health")
    elif a.cmd == "incident":
        call("GET", f"/api/chemo/incident/{a.order_id}")
    elif a.cmd == "lock-vial":
        call("POST", "/api/chemo/lock", {"order_id": a.order_id})
    elif a.cmd == "rollback-draft":
        call("POST", "/api/chemo/rollback-draft", {"order_id": a.order_id})
    elif a.cmd == "release-chamber":
        call("POST", "/api/chemo/release-chamber", {"order_id": a.order_id})
    elif a.cmd == "dispense":
        payload: dict = {"order_id": a.order_id}
        if a.etag is not None:
            payload["etag"] = a.etag
        elif a.version is not None:
            payload["etag"] = str(a.version)
        if a.dose_mg is not None:
            payload["dose_mg"] = a.dose_mg
        call("POST", "/api/chemo/dispense", payload)
    elif a.cmd == "dispense-log":
        call("GET", "/api/chemo/dispensed")
    elif a.cmd == "sign-shift":
        call("POST", "/api/chemo/sign-shift", {})


if __name__ == "__main__":
    main()
