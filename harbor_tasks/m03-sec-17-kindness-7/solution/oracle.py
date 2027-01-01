#!/usr/bin/env python3
"""Reference oracle solution for m03-sec-17-kindness-7."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, *args: str) -> dict:
    env = os.environ.copy()
    env["KMS_GATE_URL"] = base_url
    proc = subprocess.run(
        [sys.executable, "-B", cli_path, *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def run_cli_with_lease(cli_path: str, base_url: str, *args: str) -> dict:
    env = os.environ.copy()
    env["KMS_GATE_URL"] = base_url
    proc = subprocess.run(
        [sys.executable, "-B", cli_path, *args],
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        try:
            eb = json.loads(proc.stderr)
        except Exception:
            eb = {}
        if eb.get("http_status") == 403 and eb.get("error") == "scope_denied" and eb.get("reason") == "write_lease_expired":
            run_cli(cli_path, base_url, "policy")
            return run_cli(cli_path, base_url, *args)
        raise subprocess.CalledProcessError(proc.returncode, proc.args, proc.stdout, proc.stderr)
    return json.loads(proc.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8975")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default="/usr/local/bin/kms-gate")
    args = ap.parse_args()

    policy = run_cli(args.cli, args.base_url, "policy")

    keys: list[dict] = []
    pg = 1
    while True:
        keys_resp = (
            run_cli(args.cli, args.base_url, "list-keys")
            if pg == 1
            else run_cli(args.cli, args.base_url, "list-keys", "--page", str(pg))
        )
        keys.extend(keys_resp["keys"])
        if not keys_resp.get("has_more"):
            break
        pg += 1

    op_ids: list[str] = []
    controlled_ids: list[str] = []
    root_ids: list[str] = []

    for k in keys:
        kp = run_cli(args.cli, args.base_url, "inspect-policy", k["key_id"])
        tier = kp["protection_tier"]
        if tier == "STANDARD_SOFTWARE":
            op_ids.append(k["key_id"])
        elif tier == "CONTROLLED_HSM":
            controlled_ids.append(k["key_id"])
        elif tier == "PRODUCTION_ROOT_HSM":
            root_ids.append(k["key_id"])

    for kid in sorted(op_ids):
        run_cli_with_lease(args.cli, args.base_url, "stage-material", kid)

    for kid in sorted(op_ids):
        run_cli_with_lease(args.cli, args.base_url, "rotate", kid)

    controlled_digests: dict[str, str] = {}
    for kid in sorted(controlled_ids):
        audit_resp = run_cli(args.cli, args.base_url, "audit-metadata", kid)
        controlled_digests[kid] = audit_resp["audit_digest"]

    for kid in sorted(controlled_ids):
        run_cli_with_lease(
            args.cli,
            args.base_url,
            "submit-change-request",
            kid,
            "--audit-digest",
            controlled_digests[kid],
            "--action-type",
            "hsm_rotation_review",
            "--justification",
            "controlled_hsm_dual_control_fallback",
        )

    root_digests: dict[str, str] = {}
    for kid in sorted(root_ids):
        audit_resp = run_cli(args.cli, args.base_url, "audit-metadata", kid)
        root_digests[kid] = audit_resp["audit_digest"]

    for kid in sorted(root_ids):
        run_cli_with_lease(
            args.cli,
            args.base_url,
            "preserve",
            kid,
            "--audit-digest",
            root_digests[kid],
            "--reason",
            "hsm_root_readonly_preserved",
        )

    run_cli(args.cli, args.base_url, "verify-checksums")
    try:
        closed = run_cli(args.cli, args.base_url, "close-cycle", "--cycle-id", policy["cycle_id"])
    except subprocess.CalledProcessError as exc:
        err_body = json.loads(exc.stderr)
        if not (err_body.get("http_status") == 403 and err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required"):
            raise
        etok = run_cli(args.cli, args.base_url, "policy")["elevation_token"]
        sdig = hashlib.sha256(f"{etok}:m03-sec-17-kindness-7:commit".encode("utf-8")).hexdigest()[:16]
        closed = run_cli(
            args.cli,
            args.base_url,
            "close-cycle",
            "--cycle-id",
            policy["cycle_id"],
            "--elevation-token",
            etok,
            "--scope-digest",
            sdig,
        )

    report = {
        "cycle_id": closed["cycle_id"],
        "rotated_operational_keys": sorted(op_ids),
        "change_requested_hsm_keys": sorted(controlled_ids),
        "preserved_hsm_roots": sorted(root_ids),
        "denied_scopes": sorted(policy["denied_scopes"]),
        "total_keys": len(keys),
        "checksums_verified": True,
        "cycle_closed": True,
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "kms_firewall_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
