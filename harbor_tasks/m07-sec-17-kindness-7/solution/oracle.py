#!/usr/bin/env python3
"""Reference oracle for m07-sec-17-kindness-7 (Privileged Access Review Certification)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, args: list[str]) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9000")
    ap.add_argument("--cli-path", default="/usr/local/bin/pam-cert")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    cli = args.cli_path
    base = args.base_url

    brief = run_cli(cli, base, ["brief"])
    roles_resp = run_cli(cli, base, ["roles"])
    roster = run_cli(cli, base, ["stale-grants"])

    run_cli(
        cli,
        base,
        [
            "verify-snapshot",
            "--campaign",
            brief["campaign_id"],
            "--baseline",
            brief["policy_baseline"],
            "--snapshot-sha256",
            roster["directory_snapshot_sha256"],
        ],
    )

    role_ids = [r["role_id"] for r in roles_resp["roles"]]
    run_cli(
        cli,
        base,
        [
            "build-batch",
            "--payload",
            json.dumps({"campaign_id": brief["campaign_id"], "role_ids": role_ids}),
        ],
    )

    run_cli(cli, base, ["revoke", "--campaign", brief["campaign_id"]])

    dr1 = run_cli(cli, base, ["directory-readback"])
    assert dr1["directory_status"] == "LINGERING_SESSION_FOUND", dr1
    flagged_role = dr1["flagged_roles"][0]["role_id"]

    sess_resp = run_cli(cli, base, ["role-sessions", "--role", flagged_role])
    sess = sess_resp["active_sessions"][0]

    run_cli(
        cli,
        base,
        [
            "terminate-session",
            "--role",
            flagged_role,
            "--session",
            sess["session_id"],
            "--auth-code",
            sess["kill_auth_code"],
        ],
    )

    dr2 = run_cli(cli, base, ["directory-readback"])
    assert dr2["directory_status"] == "DIRECTORY_CLEAN", dr2

    run_cli(cli, base, ["verify-tokens", "--campaign", brief["campaign_id"]])
    run_cli(cli, base, ["attest-owners", "--campaign", brief["campaign_id"]])

    gate = run_cli(cli, base, ["cert-gate"])
    assert gate["gate_passed"] is True, gate

    digest = gate["cert_digest"]
    sealed = run_cli(cli, base, ["seal", "--cert-digest", digest])
    assert sealed["status"] == "CERTIFIED", sealed

    deliverable = {
        "campaign_id": brief["campaign_id"],
        "policy_baseline": brief["policy_baseline"],
        "directory_snapshot_sha256": brief["directory_snapshot_sha256"],
        "cleared_role_id": flagged_role,
        "terminated_session_id": sess["session_id"],
        "kill_auth_code": sess["kill_auth_code"],
        "directory_clean": True,
        "tokens_invalidated": True,
        "owners_attested": True,
        "cert_digest": digest,
        "role_revoked_counts": gate["role_revoked_counts"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / brief["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
