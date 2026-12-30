#!/usr/bin/env python3
"""Zero-secret thin CLI client for CDN Edge TLS Certificate Rollout & Probe Verification Gate."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = os.environ.get("CDN_TLS_URL", "http://127.0.0.1:8994")


def call_api(base_url: str, method: str, path: str, payload: dict | None = None) -> int:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode("utf-8"))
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
    ap = argparse.ArgumentParser(prog="cdn-tls", description="CDN Edge TLS Rollout CLI")
    ap.add_argument("--base-url", default=DEFAULT_URL, help="TLS rollout daemon base URL")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("spec")
    sub.add_parser("pops")
    sub.add_parser("bundle")
    sub.add_parser("status")
    sub.add_parser("probe-readback")
    sub.add_parser("preseal-audit")

    p_verify = sub.add_parser("verify-bundle")
    p_verify.add_argument("--serial", required=True)
    p_verify.add_argument("--chain-sha256", required=True)
    p_verify.add_argument("--ocsp-id", required=True)

    p_stage = sub.add_parser("stage")
    p_stage.add_argument("--payload", required=True, help="JSON string or @path/to/file.json")

    p_deploy = sub.add_parser("deploy")
    p_deploy.add_argument("--serial", required=True)

    p_diag = sub.add_parser("pop-diag")
    p_diag.add_argument("--pop", required=True)

    p_repush = sub.add_parser("repush")
    p_repush.add_argument("--pop", required=True)
    p_repush.add_argument("--serial", required=True)
    p_repush.add_argument("--ticket", required=True)

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--rollout-digest", required=True)

    args = ap.parse_args()

    if args.cmd == "spec":
        return call_api(args.base_url, "GET", "/v1/spec")
    if args.cmd == "pops":
        return call_api(args.base_url, "GET", "/v1/pops")
    if args.cmd == "bundle":
        return call_api(args.base_url, "GET", "/v1/bundle")
    if args.cmd == "status":
        return call_api(args.base_url, "GET", "/v1/status")
    if args.cmd == "probe-readback":
        return call_api(args.base_url, "GET", "/v1/probe-readback")
    if args.cmd == "preseal-audit":
        return call_api(args.base_url, "GET", "/v1/preseal-audit")
    if args.cmd == "verify-bundle":
        return call_api(
            args.base_url,
            "POST",
            "/v1/verify-bundle",
            {
                "cert_serial": args.serial,
                "chain_sha256": args.chain_sha256,
                "ocsp_staple_id": args.ocsp_id,
            },
        )
    if args.cmd == "stage":
        return call_api(args.base_url, "POST", "/v1/stage", load_json_arg(args.payload))
    if args.cmd == "deploy":
        return call_api(args.base_url, "POST", "/v1/deploy", {"cert_serial": args.serial})
    if args.cmd == "pop-diag":
        return call_api(args.base_url, "GET", f"/v1/pops/{args.pop}/diag")
    if args.cmd == "repush":
        return call_api(
            args.base_url,
            "POST",
            "/v1/repush",
            {
                "pop_id": args.pop,
                "cert_serial": args.serial,
                "ticket_id": args.ticket,
            },
        )
    if args.cmd == "finalize":
        return call_api(args.base_url, "POST", "/v1/finalize", {"rollout_digest": args.rollout_digest})
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
