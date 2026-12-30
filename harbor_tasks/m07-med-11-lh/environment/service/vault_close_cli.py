#!/usr/bin/env python3
"""Zero-secret thin CLI client for Hospital Formulary Narcotic Vault Closeout."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = os.environ.get("VAULT_CLOSE_URL", "http://127.0.0.1:8992")


def call_api(base_url: str, method: str, path: str, payload: dict | None = None) -> int:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")
            print(body)
            return 0
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        sys.stderr.write(f"HTTP {exc.code}: {body}\n")
        return 1


def load_json_arg(raw_or_file: str) -> dict:
    if raw_or_file.startswith("@"):
        with open(raw_or_file[1:], "r", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(raw_or_file)


def main() -> int:
    ap = argparse.ArgumentParser(prog="vault-close", description="Narcotic Vault Closeout CLI")
    ap.add_argument("--base-url", default=DEFAULT_URL, help="Vault daemon base URL")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("policy")
    sub.add_parser("stations")
    sub.add_parser("witness-logs")
    sub.add_parser("status")
    sub.add_parser("witness-readback")
    sub.add_parser("preseal-check")

    p_audit = sub.add_parser("audit-discrepancies")
    p_audit.add_argument("--payload", required=True, help="JSON string or @path/to/file.json")

    p_submit = sub.add_parser("submit-batch")
    p_submit.add_argument("--payload", required=True, help="JSON string or @path/to/file.json")

    p_delta = sub.add_parser("adc-delta")
    p_delta.add_argument("--station", required=True)

    p_amend = sub.add_parser("amend-station")
    p_amend.add_argument("--station", required=True)
    p_amend.add_argument("--adjusted-count", type=int, required=True)
    p_amend.add_argument("--delta-id", required=True)

    p_seal = sub.add_parser("seal")
    p_seal.add_argument("--seal-digest", required=True)

    args = ap.parse_args()

    if args.cmd == "policy":
        return call_api(args.base_url, "GET", "/policy")
    if args.cmd == "stations":
        return call_api(args.base_url, "GET", "/stations")
    if args.cmd == "witness-logs":
        return call_api(args.base_url, "GET", "/witness-logs")
    if args.cmd == "status":
        return call_api(args.base_url, "GET", "/status")
    if args.cmd == "witness-readback":
        return call_api(args.base_url, "GET", "/witness-readback")
    if args.cmd == "preseal-check":
        return call_api(args.base_url, "GET", "/preseal-check")
    if args.cmd == "audit-discrepancies":
        return call_api(args.base_url, "POST", "/audit-discrepancies", load_json_arg(args.payload))
    if args.cmd == "submit-batch":
        return call_api(args.base_url, "POST", "/submit-batch", load_json_arg(args.payload))
    if args.cmd == "adc-delta":
        q = urllib.parse.urlencode({"station_id": args.station})
        return call_api(args.base_url, "GET", f"/adc-delta?{q}")
    if args.cmd == "amend-station":
        return call_api(
            args.base_url,
            "POST",
            "/amend-station",
            {
                "station_id": args.station,
                "adjusted_count": args.adjusted_count,
                "delta_id": args.delta_id,
            },
        )
    if args.cmd == "seal":
        return call_api(args.base_url, "POST", "/seal", {"seal_digest": args.seal_digest})
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
