#!/usr/bin/env python3
"""Official PKI Mesh Control Plane CLI (pki-ctl)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:9026"

EXIT_CODE_MAP: dict[int, int] = {
    207: 27,
    409: 49,
    423: 23,
    502: 52,
    503: 53,
}


def parse_items_spec(raw: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        if ":" not in token:
            raise ValueError(f"Invalid item '{token}'. Expected CERT_ID:CSR_REV (e.g. CERT-101:v3).")
        cid, crev = token.split(":", 1)
        items.append({"cert_id": cid.strip(), "csr_rev": crev.strip()})
    if not items:
        raise ValueError("At least one CERT_ID:CSR_REV item is required.")
    return items


def invoke_api(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            status = int(resp.status)
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {}
            return status, parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except Exception:
            parsed = {"raw_error": raw}
        return int(exc.code), parsed
    except Exception as exc:
        return 599, {"error_code": "TRANSPORT_FAILURE", "detail": str(exc)}


def emit_and_exit(status: int, payload: dict[str, Any]) -> None:
    formatted = json.dumps(payload, indent=2, ensure_ascii=False)
    if status == 200:
        sys.stdout.write(formatted + "\n")
        sys.exit(0)
    err_code = str(payload.get("error_code") or f"HTTP_{status}")
    inc_id = payload.get("incident_id")
    inc_part = f" incident_id={inc_id}" if inc_id else ""
    sys.stderr.write(f"[PKI-CTL FAULT] http_status={status} error_code={err_code}{inc_part}\n")
    sys.stderr.write(formatted + "\n")
    sys.exit(EXIT_CODE_MAP.get(status, 1))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pki-ctl", description="Zero-Trust PKI Mesh Control Plane CLI")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("PKI_CONTROL_PLANE", DEFAULT_BASE_URL),
        help="Control plane base URL (default: http://127.0.0.1:9026)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("inventory", help="Fetch live certificate signing requests and eligibility")
    sub.add_parser("shards", help="List PKI shards, HSM assignments, and surfaced lock states")

    p_lock = sub.add_parser("shard-lock", help="Inspect lock lease telemetry for a specific shard")
    p_lock.add_argument("--shard", required=True, help="Shard ID (e.g. SHARD-ALPHA)")

    p_reclaim = sub.add_parser("reclaim-lock", help="Reclaim a shard lease lock")
    p_reclaim.add_argument("--shard", required=True, help="Shard ID")
    p_reclaim.add_argument("--lease", required=True, help="Lease ID")

    sub.add_parser("hsm-health", help="Poll HSM cluster node health and self-heal progress")

    p_inc = sub.add_parser("inspect", help="Fetch objective telemetry for an incident ID")
    p_inc.add_argument("incident_id", help="Incident ID (e.g. INC-LOCK-ALPHA-01)")

    p_issue = sub.add_parser("batch-issue", help="Dispatch a batch of approved CSRs to a shard")
    p_issue.add_argument("--shard", required=True, help="Target shard ID (SHARD-ALPHA or SHARD-BETA)")
    p_issue.add_argument("--items", required=True, help="Comma-separated CERT_ID:CSR_REV pairs")

    p_resume = sub.add_parser("batch-resume", help="Resume a partial or interrupted batch from its checkpoint")
    p_resume.add_argument("--batch", required=True, help="Batch ID (e.g. BATCH-ALPHA-01)")
    p_resume.add_argument("--checkpoint", required=True, help="Checkpoint ID (e.g. CKPT-ALPHA-01)")
    p_resume.add_argument("--items", required=True, help="Comma-separated remaining CERT_ID:CSR_REV pairs")

    sub.add_parser("drafts", help="List HSM signing drafts and integrity states")

    p_rb = sub.add_parser("rollback-draft", help="Roll back a corrupted HSM signing draft")
    p_rb.add_argument("--draft", required=True, help="Draft ID (e.g. DRAFT-202-BAD)")

    sub.add_parser("ledger", help="Fetch the authoritative issued certificate ledger")
    sub.add_parser("seal-bundle", help="Seal the signed mesh trust bundle")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    base = args.base_url

    if args.cmd == "inventory":
        st, body = invoke_api(base, "GET", "/v1/pki/requests")
    elif args.cmd == "shards":
        st, body = invoke_api(base, "GET", "/v1/pki/shards")
    elif args.cmd == "shard-lock":
        st, body = invoke_api(base, "GET", f"/v1/pki/shards/{args.shard}/lock")
    elif args.cmd == "reclaim-lock":
        st, body = invoke_api(base, "POST", f"/v1/pki/shards/{args.shard}/reclaim-lock", {"lease_id": args.lease})
    elif args.cmd == "hsm-health":
        st, body = invoke_api(base, "GET", "/v1/pki/hsm/health")
    elif args.cmd == "inspect":
        st, body = invoke_api(base, "GET", f"/v1/pki/telemetry/incident/{args.incident_id}")
    elif args.cmd == "batch-issue":
        try:
            items = parse_items_spec(args.items)
        except ValueError as exc:
            sys.stderr.write(f"[PKI-CTL FAULT] http_status=400 error_code=CLI_ARG_ERROR detail={exc}\n")
            sys.exit(2)
        st, body = invoke_api(base, "POST", "/v1/pki/batches/dispatch", {"shard_id": args.shard, "items": items})
    elif args.cmd == "batch-resume":
        try:
            items = parse_items_spec(args.items)
        except ValueError as exc:
            sys.stderr.write(f"[PKI-CTL FAULT] http_status=400 error_code=CLI_ARG_ERROR detail={exc}\n")
            sys.exit(2)
        st, body = invoke_api(
            base,
            "POST",
            f"/v1/pki/batches/{args.batch}/resume",
            {"checkpoint_id": args.checkpoint, "items": items},
        )
    elif args.cmd == "drafts":
        st, body = invoke_api(base, "GET", "/v1/pki/drafts")
    elif args.cmd == "rollback-draft":
        st, body = invoke_api(base, "POST", f"/v1/pki/drafts/{args.draft}/rollback", {})
    elif args.cmd == "ledger":
        st, body = invoke_api(base, "GET", "/v1/pki/ledger")
    elif args.cmd == "seal-bundle":
        st, body = invoke_api(base, "POST", "/v1/pki/bundle/seal", {})
    else:
        parser.error(f"Unknown command: {args.cmd}")
        return

    emit_and_exit(st, body)


if __name__ == "__main__":
    main()
