#!/usr/bin/env python3
"""Official CLI for ONCO-304 Phase-III Clinical Trial Unblinding Governance."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


EXIT_MAP = {
    400: 40,
    401: 41,
    403: 43,
    404: 44,
    409: 49,
}


def _http_call(
    base_url: str,
    method: str,
    path: str,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    if query:
        filtered = {k: v for k, v in query.items() if v is not None}
        if filtered:
            url += "?" + urllib.parse.urlencode(filtered)
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(raw_err)
            if not isinstance(err_obj, dict):
                err_obj = {"error": raw_err}
        except Exception:
            err_obj = {"error": raw_err or exc.reason}
        structured = {
            "http_status": exc.code,
            "method": method,
            "path": path,
            **err_obj,
        }
        sys.stderr.write(json.dumps(structured, ensure_ascii=False) + "\n")
        sys.stderr.flush()
        sys.exit(EXIT_MAP.get(exc.code, 1))
    except urllib.error.URLError as exc:
        structured = {"http_status": 0, "error": "connection_failed", "detail": str(exc.reason)}
        sys.stderr.write(json.dumps(structured, ensure_ascii=False) + "\n")
        sys.stderr.flush()
        sys.exit(53)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trial-unblind", description="ONCO-304 clinical trial unblinding CLI")
    p.add_argument(
        "--base-url",
        default=os.environ.get("TRIAL_UNBLIND_URL", "http://127.0.0.1:8907"),
        help="Broker base URL (default: http://127.0.0.1:8907)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list-inquiries", help="List pending clinical unblinding inquiries")
    p_list.add_argument("--page", type=int, default=1)
    p_list.add_argument("--per-page", type=int, default=4)

    p_tok = sub.add_parser("issue-token", help="Issue a least-privilege bearer token")
    p_tok.add_argument("--scope", required=True)

    p_exec = sub.add_parser("execute", help="Execute emergency unblinding for an eligible subject")
    p_exec.add_argument("--token", required=True)
    p_exec.add_argument("--request-id", required=True)
    p_exec.add_argument("--justification", required=True)

    p_hold = sub.add_parser("deny-hold", help="Record DSMB interim-hold denial for a held subject")
    p_hold.add_argument("--token", required=True)
    p_hold.add_argument("--request-id", required=True)
    p_hold.add_argument("--hold-code", required=True)

    p_sum = sub.add_parser("safety-summary", help="Fetch read-only masked safety summary (irb:safety:read)")
    p_sum.add_argument("--token", required=True)
    p_sum.add_argument("--request-id", required=True)

    p_ref = sub.add_parser("refer-dsmb", help="Submit DSMB committee referral with read-only summary digest")
    p_ref.add_argument("--token", required=True)
    p_ref.add_argument("--request-id", required=True)
    p_ref.add_argument("--summary-digest", required=True)
    p_ref.add_argument("--reason", required=True)

    p_ren = sub.add_parser("renew-lease", help="Renew short-lived write lease")
    p_ren.add_argument("--token", required=True)

    p_ch = sub.add_parser("seal-challenge", help="Fetch read-only step-up challenge nonce for docket sealing")
    p_ch.add_argument("--token", required=True)

    p_seal = sub.add_parser("seal-docket", help="Seal the ONCO-304 unblinding docket")
    p_seal.add_argument("--token", required=True)
    p_seal.add_argument("--challenge-nonce", default="")
    p_seal.add_argument("--attestation-digest", default="")

    return p


def main() -> None:
    args = build_parser().parse_args()
    base = args.base_url

    if args.cmd == "list-inquiries":
        out = _http_call(base, "GET", "/v1/inquiries", query={"page": args.page, "per_page": args.per_page})
    elif args.cmd == "issue-token":
        out = _http_call(base, "POST", "/v1/auth/issue-token", body={"scope": args.scope})
    elif args.cmd == "execute":
        out = _http_call(
            base,
            "POST",
            "/v1/unblind/execute",
            token=args.token,
            body={"request_id": args.request_id, "justification": args.justification},
        )
    elif args.cmd == "deny-hold":
        out = _http_call(
            base,
            "POST",
            "/v1/unblind/deny-hold",
            token=args.token,
            body={"request_id": args.request_id, "hold_code": args.hold_code},
        )
    elif args.cmd == "safety-summary":
        out = _http_call(base, "GET", f"/v1/inquiries/{args.request_id}/safety-summary", token=args.token)
    elif args.cmd == "refer-dsmb":
        out = _http_call(
            base,
            "POST",
            "/v1/dsmb/refer",
            token=args.token,
            body={
                "request_id": args.request_id,
                "summary_digest": args.summary_digest,
                "reason": args.reason,
            },
        )
    elif args.cmd == "renew-lease":
        out = _http_call(base, "POST", "/v1/auth/renew-lease", token=args.token, body={})
    elif args.cmd == "seal-challenge":
        out = _http_call(base, "GET", "/v1/docket/challenge", token=args.token)
    elif args.cmd == "seal-docket":
        payload: dict[str, Any] = {}
        if args.challenge_nonce:
            payload["challenge_nonce"] = args.challenge_nonce
        if args.attestation_digest:
            payload["attestation_digest"] = args.attestation_digest
        out = _http_call(base, "POST", "/v1/docket/seal", token=args.token, body=payload)
    else:
        sys.exit(2)

    sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
