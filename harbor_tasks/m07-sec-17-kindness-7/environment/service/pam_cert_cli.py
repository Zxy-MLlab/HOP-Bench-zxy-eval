#!/usr/bin/env python3
"""Zero-secret thin CLI client for m07-sec-17-kindness-7 (Privileged Access Review Certification)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = os.environ.get("PAM_CERT_URL", "http://127.0.0.1:9000")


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
    ap = argparse.ArgumentParser(prog="pam-cert", description="Privileged Access Review Certification CLI")
    ap.add_argument("--base-url", default=DEFAULT_URL, help="PAM certification daemon base URL")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("brief")
    sub.add_parser("roles")
    sub.add_parser("stale-grants")
    sub.add_parser("status")
    sub.add_parser("directory-readback")
    sub.add_parser("cert-gate")

    p_snap = sub.add_parser("verify-snapshot")
    p_snap.add_argument("--campaign", required=True)
    p_snap.add_argument("--baseline", required=True)
    p_snap.add_argument("--snapshot-sha256", required=True)

    p_batch = sub.add_parser("build-batch")
    p_batch.add_argument("--payload", required=True, help="JSON string or @path/to/file.json")

    p_rev = sub.add_parser("revoke")
    p_rev.add_argument("--campaign", required=True)

    p_sess = sub.add_parser("role-sessions")
    p_sess.add_argument("--role", required=True)

    p_term = sub.add_parser("terminate-session")
    p_term.add_argument("--role", required=True)
    p_term.add_argument("--session", required=True)
    p_term.add_argument("--auth-code", required=True)

    p_tok = sub.add_parser("verify-tokens")
    p_tok.add_argument("--campaign", required=True)

    p_att = sub.add_parser("attest-owners")
    p_att.add_argument("--campaign", required=True)

    p_seal = sub.add_parser("seal")
    p_seal.add_argument("--cert-digest", required=True)

    args = ap.parse_args()

    if args.cmd == "brief":
        return call_api(args.base_url, "GET", "/pam/v1/brief")
    if args.cmd == "roles":
        return call_api(args.base_url, "GET", "/pam/v1/roles")
    if args.cmd == "stale-grants":
        return call_api(args.base_url, "GET", "/pam/v1/stale-grants")
    if args.cmd == "status":
        return call_api(args.base_url, "GET", "/pam/v1/status")
    if args.cmd == "directory-readback":
        return call_api(args.base_url, "GET", "/pam/v1/directory-readback")
    if args.cmd == "cert-gate":
        return call_api(args.base_url, "GET", "/pam/v1/cert-gate")
    if args.cmd == "verify-snapshot":
        return call_api(
            args.base_url,
            "POST",
            "/pam/v1/verify-snapshot",
            {
                "campaign_id": args.campaign,
                "policy_baseline": args.baseline,
                "directory_snapshot_sha256": args.snapshot_sha256,
            },
        )
    if args.cmd == "build-batch":
        return call_api(args.base_url, "POST", "/pam/v1/build-batch", load_json_arg(args.payload))
    if args.cmd == "revoke":
        return call_api(args.base_url, "POST", "/pam/v1/revoke", {"campaign_id": args.campaign})
    if args.cmd == "role-sessions":
        return call_api(args.base_url, "GET", f"/pam/v1/roles/{args.role}/sessions")
    if args.cmd == "terminate-session":
        return call_api(
            args.base_url,
            "POST",
            "/pam/v1/terminate-session",
            {
                "role_id": args.role,
                "session_id": args.session,
                "kill_auth_code": args.auth_code,
            },
        )
    if args.cmd == "verify-tokens":
        return call_api(args.base_url, "POST", "/pam/v1/verify-tokens", {"campaign_id": args.campaign})
    if args.cmd == "attest-owners":
        return call_api(args.base_url, "POST", "/pam/v1/attest-owners", {"campaign_id": args.campaign})
    if args.cmd == "seal":
        return call_api(args.base_url, "POST", "/pam/v1/seal", {"cert_digest": args.cert_digest})
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
