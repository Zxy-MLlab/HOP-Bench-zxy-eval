#!/usr/bin/env python3
"""Zero-secret thin CLI client for m07-sec-13-lh (Zero-Trust mTLS Mesh Policy Publish)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = os.environ.get("MESH_PUB_URL", "http://127.0.0.1:8998")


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


def load_json_arg(raw_or_file: str) -> dict | list:
    if raw_or_file.startswith("@"):
        with open(raw_or_file[1:], "r", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(raw_or_file)


def main() -> int:
    ap = argparse.ArgumentParser(prog="mesh-pub", description="Zero-Trust mTLS Mesh Policy Publish CLI")
    ap.add_argument("--base-url", default=DEFAULT_URL, help="Mesh publish daemon base URL")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("charter")
    sub.add_parser("namespaces")
    sub.add_parser("policy-bundle")
    sub.add_parser("status")
    sub.add_parser("drift-readback")
    sub.add_parser("handshake-check")
    sub.add_parser("signoff-gate")

    p_val = sub.add_parser("validate-trust")
    p_val.add_argument("--revision", required=True)
    p_val.add_argument("--trust-domain", required=True)
    p_val.add_argument("--sha256", required=True)

    p_plan = sub.add_parser("compile-plan")
    p_plan.add_argument("--payload", required=True, help="JSON string or @path/to/file.json")

    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--revision", required=True)

    p_diag = sub.add_parser("sidecar-diag")
    p_diag.add_argument("--ns", required=True)

    p_resync = sub.add_parser("resync")
    p_resync.add_argument("--ns", required=True)
    p_resync.add_argument("--revision", required=True)
    p_resync.add_argument("--token", required=True)

    p_seal = sub.add_parser("seal")
    p_seal.add_argument("--attestation-hash", required=True)
    p_seal.add_argument("--journal", required=True, help="JSON array or @path/to/file.json")

    args = ap.parse_args()

    if args.cmd == "charter":
        return call_api(args.base_url, "GET", "/api/mesh/charter")
    if args.cmd == "namespaces":
        return call_api(args.base_url, "GET", "/api/mesh/namespaces")
    if args.cmd == "policy-bundle":
        return call_api(args.base_url, "GET", "/api/mesh/policy-bundle")
    if args.cmd == "status":
        return call_api(args.base_url, "GET", "/api/mesh/status")
    if args.cmd == "drift-readback":
        return call_api(args.base_url, "GET", "/api/mesh/drift-readback")
    if args.cmd == "handshake-check":
        return call_api(args.base_url, "POST", "/api/mesh/handshake-check", {})
    if args.cmd == "signoff-gate":
        return call_api(args.base_url, "GET", "/api/mesh/signoff-gate")
    if args.cmd == "validate-trust":
        return call_api(
            args.base_url,
            "POST",
            "/api/mesh/validate-trust",
            {
                "policy_revision": args.revision,
                "trust_domain": args.trust_domain,
                "policy_sha256": args.sha256,
            },
        )
    if args.cmd == "compile-plan":
        return call_api(args.base_url, "POST", "/api/mesh/compile-plan", load_json_arg(args.payload))
    if args.cmd == "apply":
        return call_api(args.base_url, "POST", "/api/mesh/apply", {"policy_revision": args.revision})
    if args.cmd == "sidecar-diag":
        return call_api(args.base_url, "GET", f"/api/mesh/namespaces/{args.ns}/sidecar-diag")
    if args.cmd == "resync":
        return call_api(
            args.base_url,
            "POST",
            "/api/mesh/resync",
            {
                "namespace_id": args.ns,
                "policy_revision": args.revision,
                "resync_token": args.token,
            },
        )
    if args.cmd == "seal":
        return call_api(args.base_url, "POST", "/api/mesh/seal", {"attestation_hash": args.attestation_hash, "impact_journal": load_json_arg(args.journal)})
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
