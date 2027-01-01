#!/usr/bin/env python3
"""Official CLI client for Interbank Clearinghouse Batch-Tranche 2PC Service (m06-fin-01)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

EXIT_CODE_MAP = {
    207: 27,
    400: 40,
    403: 43,
    404: 44,
    409: 49,
    503: 53,
    504: 54,
}


def _call(base_url: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw) if raw else {}
            return resp.status, payload
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            payload = json.loads(raw) if raw else {"error": str(exc)}
        except Exception:
            payload = {"error": raw or str(exc)}
        return exc.code, payload
    except Exception as exc:
        return 599, {"error": "connection_error", "code": "CONNECTION_ERROR", "detail": str(exc)}


def main() -> int:
    ap = argparse.ArgumentParser(prog="clr-cli", description="Interbank Clearinghouse Batch-Tranche 2PC CLI")
    ap.add_argument(
        "--base-url",
        default=os.environ.get("CLR_2PC_URL", "http://127.0.0.1:8963"),
        help="Clearinghouse API base URL (default: $CLR_2PC_URL or http://127.0.0.1:8963)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("batch", help="Fetch settlement tranches and transfer manifest")

    p_res = sub.add_parser("reserve", help="Reserve funds for a transfer or an entire tranche")
    g_res = p_res.add_mutually_exclusive_group(required=True)
    g_res.add_argument("--tx", dest="tx_id", help="Single transfer ID (e.g. CLR-101)")
    g_res.add_argument("--tranche", dest="tranche_id", help="Tranche ID (e.g. TRANCHE-A)")

    p_com = sub.add_parser("commit-tranche", help="Submit a batch or incremental resume commit for a tranche")
    p_com.add_argument("tranche_id", help="Target tranche ID")
    p_com.add_argument("--checkpoint-seq", type=int, default=None, help="Expected tranche checkpoint_seq")
    g_it = p_com.add_mutually_exclusive_group(required=True)
    g_it.add_argument("--items-json", help="JSON array of {tx_id, reservation_token, etag}")
    g_it.add_argument("--items-file", type=Path, help="Path to JSON file containing items array")

    p_cp = sub.add_parser("checkpoint", help="Fetch authoritative persisted checkpoint for a tranche")
    p_cp.add_argument("tranche_id")

    p_inc = sub.add_parser("incident", help="Fetch objective fault telemetry for a tranche")
    p_inc.add_argument("tranche_id")

    p_st = sub.add_parser("status", help="Fetch authoritative status and current etag for a single transfer")
    p_st.add_argument("tx_id")

    sub.add_parser("ledger", help="Fetch global clearinghouse settlement ledger")
    sub.add_parser("close", help="Close settlement window and obtain final seal")

    args = ap.parse_args()
    base = args.base_url

    if args.cmd == "batch":
        st, payload = _call(base, "GET", "/api/clearing/batch")
    elif args.cmd == "reserve":
        req_body = {"tx_id": args.tx_id} if args.tx_id else {"tranche_id": args.tranche_id}
        st, payload = _call(base, "POST", "/api/clearing/reserve", req_body)
    elif args.cmd == "commit-tranche":
        try:
            raw_items = args.items_file.read_text(encoding="utf-8") if args.items_file else args.items_json
            items = json.loads(raw_items)
        except Exception as exc:
            print(f"[CLR-CLI ERROR] invalid items JSON: {exc}", file=sys.stderr)
            return 2
        req_body = {"tranche_id": args.tranche_id, "items": items}
        if args.checkpoint_seq is not None:
            req_body["checkpoint_seq"] = args.checkpoint_seq
        st, payload = _call(base, "POST", "/api/clearing/tranche/commit", req_body)
    elif args.cmd == "checkpoint":
        st, payload = _call(base, "GET", f"/api/clearing/checkpoint/{urllib.parse.quote(args.tranche_id)}")
    elif args.cmd == "incident":
        st, payload = _call(base, "GET", f"/api/clearing/incident/{urllib.parse.quote(args.tranche_id)}")
    elif args.cmd == "status":
        st, payload = _call(base, "GET", f"/api/clearing/status/{urllib.parse.quote(args.tx_id)}")
    elif args.cmd == "ledger":
        st, payload = _call(base, "GET", "/api/clearing/ledger")
    elif args.cmd == "close":
        st, payload = _call(base, "POST", "/api/clearing/close", {})
    else:
        print(f"[CLR-CLI ERROR] unknown command: {args.cmd}", file=sys.stderr)
        return 2

    if st == 200:
        print(json.dumps(payload, indent=2))
        return 0

    code = payload.get("code", payload.get("error", "HTTP_ERROR")) if isinstance(payload, dict) else "HTTP_ERROR"
    print(f"[CLR-CLI FAULT] HTTP {st} {code}: {json.dumps(payload)}", file=sys.stderr)
    return EXIT_CODE_MAP.get(st, max(1, min(125, st % 100 or 1)))


if __name__ == "__main__":
    raise SystemExit(main())
