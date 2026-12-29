#!/usr/bin/env python3
"""Reference oracle for m06-sec-18-kindness-7 (Container Runtime Admission-Policy 2PC Push Recovery)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, ADM_2PC_URL=base_url)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("ADM_2PC_URL", "http://127.0.0.1:9031"))
    ap.add_argument("--cli", default=os.environ.get("ADM_2PC_CLI", "adm-2pc"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    rc, pol_resp = run_cli(a.cli, a.base_url, "list-policies")
    assert rc == 0, pol_resp
    rc, _ = run_cli(a.cli, a.base_url, "webhook-health")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "schema-version")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "dry-run-lint")
    assert rc == 0

    policies = pol_resp["policies"]
    valid = [p for p in policies if p["validation_status"] == "STAGED_VALID"]
    rejected = sorted(p["policy_id"] for p in policies if p["validation_status"] != "STAGED_VALID")

    for p in valid:
        rc, resp = run_cli(a.cli, a.base_url, "prepare", p["policy_id"])
        assert rc == 0, resp

    revisions: dict[str, str] = {}
    need_reconcile = False
    for p in valid:
        pid = p["policy_id"]
        rc, resp = run_cli(a.cli, a.base_url, "push", pid)
        if rc == 0:
            revisions[pid] = resp["revision_hash"]
        elif rc == 53 and resp.get("fault_mode") == "fault_pre_commit":
            rc2, resp2 = run_cli(a.cli, a.base_url, "push", pid)
            assert rc2 == 0, resp2
            revisions[pid] = resp2["revision_hash"]
        elif rc == 54 and resp.get("fault_mode") == "fault_post_commit":
            need_reconcile = True
        else:
            raise RuntimeError(f"Unexpected push exit {rc} for {pid}: {resp}")

    if need_reconcile:
        rc, ledger = run_cli(a.cli, a.base_url, "push-ledger")
        assert rc == 0, ledger
        for row in ledger["pushed"]:
            revisions[row["policy_id"]] = row["revision_hash"]

    rc, enf = run_cli(a.cli, a.base_url, "verify-enforcement")
    assert rc == 0 and enf.get("webhook_sync") == "IN_SYNC", enf

    rc, locked = run_cli(a.cli, a.base_url, "lock-rollout")
    assert rc == 0, locked

    deliverable = {
        "task_id": "m06-sec-18-kindness-7",
        "cluster_mesh": pol_resp["cluster_mesh"],
        "pushed_policies": sorted(revisions.keys()),
        "rejected_syntax_policies": rejected,
        "revision_hashes": {k: revisions[k] for k in sorted(revisions)},
        "total_rules_enforced": locked["total_rules_enforced"],
        "rollout_lock_token": locked["rollout_lock_token"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "admission_push_audit.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
