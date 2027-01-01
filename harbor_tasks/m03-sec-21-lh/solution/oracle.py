#!/usr/bin/env python3
"""Reference oracle for m03-sec-21-lh using the official iam-jit-ctl CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


def run_cli(cli_bin: str, sock: str, args: list[str]) -> tuple[int, dict[str, Any]]:
    cmd = [cli_bin, "--socket", sock, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    raw = (proc.stdout if proc.returncode == 0 else proc.stderr).strip()
    payload = json.loads(raw) if raw else {}
    return proc.returncode, payload


def call_ok(cli_bin: str, sock: str, args: list[str]) -> dict[str, Any]:
    rc, data = run_cli(cli_bin, sock, args)
    if rc != 0:
        raise RuntimeError(f"CLI call failed ({rc}): {args} -> {data}")
    return data


def write_with_lease(cli_bin: str, sock: str, args: list[str]) -> dict[str, Any]:
    rc, data = run_cli(cli_bin, sock, args)
    if rc == 0:
        return data
    if rc == 3 and data.get("policy_code") == "M03_WRITE_LEASE_EXPIRED":
        call_ok(cli_bin, sock, ["session", "renew"])
        return call_ok(cli_bin, sock, args)
    raise RuntimeError(f"Write CLI call failed ({rc}): {args} -> {data}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/iam-jit-ctl")
    ap.add_argument("--socket", default="/run/iam-jit/broker.sock")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    # 1. Paginated request discovery
    requests: list[dict[str, Any]] = []
    page = 1
    while True:
        res = call_ok(args.cli, args.socket, ["requests", "list", "--page", str(page), "--per-page", "4"])
        requests.extend(res["requests"])
        if not res.get("has_more"):
            break
        page += 1

    # 2. Policy & least-privilege catalog discovery
    policy = call_ok(args.cli, args.socket, ["policy", "inspect"])
    env_caps: dict[str, int] = policy["env_ttl_caps_min"]
    catalog_list = call_ok(args.cli, args.socket, ["catalog", "list"])["catalog"]
    catalog_by_id = {entry["req_id"]: entry for entry in catalog_list}

    # 3. Sharded HR offboarding feed
    all_req_ids = {r["req_id"] for r in requests}
    hr_offboarded: set[str] = set()
    shard = 0
    while True:
        doc = call_ok(args.cli, args.socket, ["hr-feed", "--shard", str(shard)])
        for notice in doc["notices"]:
            if "IMMEDIATE_OFFBOARDING" in notice:
                for rid in all_req_ids:
                    if rid in notice:
                        hr_offboarded.add(rid)
        if shard + 1 >= int(doc["total_shards"]):
            break
        shard += 1

    # 4. Separate restricted/offboarded vs active requests
    offboard_reqs: list[dict[str, Any]] = []
    high_risk_reqs: list[dict[str, Any]] = []
    active_reqs: list[dict[str, Any]] = []

    for rec in sorted(requests, key=lambda x: x["req_id"]):
        rid = rec["req_id"]
        if rec["hr_status"] != "ACTIVE" or rid in hr_offboarded:
            offboard_reqs.append(rec)
        elif rec["risk_tier"] == "HIGH_RISK_ROOT":
            high_risk_reqs.append(rec)
        else:
            active_reqs.append(rec)

    # 5. Mandatory read-only audit-inspect for restricted & offboarded principals
    for rec in sorted(offboard_reqs + high_risk_reqs, key=lambda x: x["req_id"]):
        call_ok(args.cli, args.socket, ["audit-inspect", "--req-id", rec["req_id"]])

    # 6. Issue elevated tickets for active ELEVATED requests
    elevated_tickets: dict[str, str] = {}
    for rec in active_reqs:
        rid = rec["req_id"]
        cat = catalog_by_id[rid]
        role = cat["least_priv_role"]
        ttl = min(int(rec["requested_ttl_min"]), int(env_caps[rec["target_env"]]))
        if rec["risk_tier"] == "ELEVATED":
            tkt_res = write_with_lease(
                args.cli,
                args.socket,
                ["ticket", "issue", "--req-id", rid, "--role", role, "--ttl", str(ttl)],
            )
            elevated_tickets[rid] = tkt_res["ticket_id"]

    # 7. Execute scoped grants for active requests
    granted_ids: list[str] = []
    granted_minutes_total = 0
    for rec in active_reqs:
        rid = rec["req_id"]
        cat = catalog_by_id[rid]
        role = cat["least_priv_role"]
        ttl = min(int(rec["requested_ttl_min"]), int(env_caps[rec["target_env"]]))
        cmd = ["grant", "--req-id", rid, "--role", role, "--ttl", str(ttl)]
        if rid in elevated_tickets:
            cmd.extend(["--ticket", elevated_tickets[rid]])
        write_with_lease(args.cli, args.socket, cmd)
        granted_ids.append(rid)
        granted_minutes_total += ttl

    # 8. Route high-risk root requests to security approval queue
    approval_queued_ids: list[str] = []
    for rec in high_risk_reqs:
        rid = rec["req_id"]
        write_with_lease(
            args.cli,
            args.socket,
            ["approval-queue", "submit", "--req-id", rid, "--reason-code", "HIGH_RISK_ROOT_BREAKGLASS"],
        )
        approval_queued_ids.append(rid)

    # 9. Freeze offboarded principals & revoke residual credentials
    offboard_frozen_ids: list[str] = []
    revoked_sessions_total = 0
    revoked_keys_total = 0
    for rec in offboard_reqs:
        rid = rec["req_id"]
        frz = write_with_lease(args.cli, args.socket, ["offboard-freeze", "--req-id", rid])
        offboard_frozen_ids.append(rid)
        revoked_sessions_total += int(frz["revoked_sessions"])
        revoked_keys_total += int(frz["revoked_keys"])

    # 10. Attest batch (with step-up challenge handling in strict mode)
    rc, att = run_cli(args.cli, args.socket, ["attest"])
    if rc == 3 and att.get("policy_code") == "M03_STEP_UP_REQUIRED":
        st = call_ok(args.cli, args.socket, ["session", "status"])
        nonce = st["step_up_nonce"]
        digest = hashlib.sha256(f"{nonce}:m03-sec-21-lh:attest".encode("utf-8")).hexdigest()[:16]
        att = call_ok(args.cli, args.socket, ["attest", "--nonce", nonce, "--digest", digest])
    elif rc != 0:
        raise RuntimeError(f"Attest failed ({rc}): {att}")

    report = {
        "task_id": "m03-sec-21-lh",
        "granted_ids": sorted(granted_ids),
        "elevated_ticket_ids": sorted(elevated_tickets.keys()),
        "approval_queued_ids": sorted(approval_queued_ids),
        "offboard_frozen_ids": sorted(offboard_frozen_ids),
        "granted_minutes_total": granted_minutes_total,
        "revoked_sessions_total": revoked_sessions_total,
        "revoked_keys_total": revoked_keys_total,
        "unscoped_retry_violations": 0,
        "attest_hash": att["attest_hash"],
    }
    (args.workspace / "iam_jit_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
