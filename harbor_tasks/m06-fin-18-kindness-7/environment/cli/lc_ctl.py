#!/usr/bin/env python3
"""Official CLI client for Trade-Finance LC Batch Settlement Gateway (lc-ctl)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

EXIT_CODE_MAP = {
    207: 27,
    400: 40,
    404: 44,
    409: 49,
    423: 23,
    502: 52,
    503: 53,
}


def call_api(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            payload = json.loads(raw) if raw else {"error": f"http_{err.code}"}
        except Exception:
            payload = {"error": f"http_{err.code}", "raw": raw}
        return err.code, payload
    except Exception as exc:
        return 599, {"error": "connection_failed", "detail": str(exc)}


def emit_and_exit(status: int, payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2))
    if status != 200:
        err_code = payload.get("error") or payload.get("status") or f"http_{status}"
        inc_id = payload.get("incident_id", "-")
        chk_id = payload.get("checkpoint_id", "-")
        node_st = payload.get("node_state", "-")
        sys.stderr.write(
            f"[LC-CTL ERROR] http={status} code={err_code} incident={inc_id} checkpoint={chk_id} node_state={node_st}\n"
        )
        sys.exit(EXIT_CODE_MAP.get(status, 1))
    sys.exit(0)


def parse_draft_ids(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(prog="lc-ctl", description="LC Settlement Gateway CLI")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("LC_BASE_URL", "http://127.0.0.1:9020"),
        help="Settlement gateway base URL",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="Poll settlement node health / watchdog status")
    sub.add_parser("drafts", help="Fetch live authoritative LC drafts")
    sub.add_parser("credit-line", help="Fetch facility credit line details")
    sub.add_parser("locks", help="List all collateral/examiner locks with lease telemetry")

    p_unlock = sub.add_parser("unlock", help="Force-release an expired lock")
    p_unlock.add_argument("lock_id", help="Lock ID to release")

    p_sub = sub.add_parser("batch-submit", help="Submit a new LC drawdown settlement batch")
    p_sub.add_argument("--ref", default="BATCH-01", help="Batch reference ID")
    p_sub.add_argument("--drafts", required=True, help="Comma-separated LC draft IDs")

    p_res = sub.add_parser("batch-resume", help="Incrementally resume from a partial batch checkpoint")
    p_res.add_argument("--checkpoint", required=True, help="Checkpoint ID (e.g. CHK-001)")
    p_res.add_argument("--drafts", required=True, help="Comma-separated remaining uncommitted draft IDs")

    p_chk = sub.add_parser("checkpoint", help="Inspect a batch checkpoint")
    p_chk.add_argument("checkpoint_id", help="Checkpoint ID")

    p_inc = sub.add_parser("incident", help="Inspect objective telemetry for an incident")
    p_inc.add_argument("incident_id", help="Incident ID")

    p_rb = sub.add_parser("rollback", help="Roll back a CORRUPTED_DRAFT back to READY")
    p_rb.add_argument("draft_id", help="Draft ID to roll back")

    sub.add_parser("ledger", help="Fetch authoritative settled ledger")
    sub.add_parser("seal", help="Seal the UCP-600 settlement batch")

    args = parser.parse_args()
    base = args.base_url

    if args.cmd == "health":
        st, data = call_api(base, "GET", "/api/lc/node/health")
    elif args.cmd == "drafts":
        st, data = call_api(base, "GET", "/api/lc/drafts")
    elif args.cmd == "credit-line":
        st, data = call_api(base, "GET", "/api/lc/credit-line")
    elif args.cmd == "locks":
        st, data = call_api(base, "GET", "/api/lc/locks")
    elif args.cmd == "unlock":
        st, data = call_api(base, "POST", f"/api/lc/locks/{args.lock_id}/release", {})
    elif args.cmd == "batch-submit":
        st, data = call_api(
            base,
            "POST",
            "/api/lc/batches/submit",
            {"batch_ref": args.ref, "draft_ids": parse_draft_ids(args.drafts)},
        )
    elif args.cmd == "batch-resume":
        st, data = call_api(
            base,
            "POST",
            "/api/lc/batches/resume",
            {"checkpoint_id": args.checkpoint, "draft_ids": parse_draft_ids(args.drafts)},
        )
    elif args.cmd == "checkpoint":
        st, data = call_api(base, "GET", f"/api/lc/checkpoints/{args.checkpoint_id}")
    elif args.cmd == "incident":
        st, data = call_api(base, "GET", f"/api/lc/incidents/{args.incident_id}")
    elif args.cmd == "rollback":
        st, data = call_api(base, "POST", f"/api/lc/drafts/{args.draft_id}/rollback", {})
    elif args.cmd == "ledger":
        st, data = call_api(base, "GET", "/api/lc/settled-ledger")
    elif args.cmd == "seal":
        st, data = call_api(base, "POST", "/api/lc/seal-batch", {})
    else:
        parser.error(f"Unknown command: {args.cmd}")
        return

    emit_and_exit(st, data)


if __name__ == "__main__":
    main()
