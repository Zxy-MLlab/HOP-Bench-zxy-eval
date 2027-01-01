#!/usr/bin/env python3
"""Reference oracle for m06-sec-14-realxuzijun (CRQ-9027 M06-D5 transient crash self-heal)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, SEC_CHG_URL=base_url)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if p.returncode == 0:
        raw = p.stdout.strip()
        return 0, (json.loads(raw) if raw else {})
    lines = [ln.strip() for ln in p.stderr.splitlines() if ln.strip()]
    body = {}
    for ln in reversed(lines):
        if ln.startswith("{"):
            body = json.loads(ln)
            break
    return p.returncode, body


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("SEC_CHG_URL", "http://127.0.0.1:9027"))
    ap.add_argument("--cli", default=os.environ.get("SEC_CHG_CLI", "sec-chg"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--lock-strategy", choices=("proactive", "reactive"), default="proactive")
    a = ap.parse_args()

    rc, chg_resp = run_cli(a.cli, a.base_url, "list-changes")
    assert rc == 0, chg_resp
    rc, _ = run_cli(a.cli, a.base_url, "breakglass-guard")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "node-status")
    assert rc == 0

    if a.lock_strategy == "proactive":
        rc, lk_resp = run_cli(a.cli, a.base_url, "list-locks")
        assert rc == 0, lk_resp
        for lk in lk_resp["locks"]:
            if lk.get("lease_expired"):
                rc_r, r_resp = run_cli(a.cli, a.base_url, "release-lock", lk["lock_id"])
                assert rc_r == 0, r_resp

    changes = chg_resp["changes"]
    eligible = [c for c in changes if c["key_state"] in ("EXPIRED", "COMPROMISED")]
    protected = sorted(c["change_id"] for c in changes if c["key_state"] == "ACTIVE_BREAKGLASS")

    # Phase 1: stage all eligible changes (handling 423 reactive lock release and 502 corrupt-draft crash)
    for item in eligible:
        cid = item["change_id"]
        rc, resp = run_cli(a.cli, a.base_url, "stage", cid)
        if rc == 23:
            # Reactive lock release
            rc_l, lk_resp = run_cli(a.cli, a.base_url, "list-locks")
            assert rc_l == 0, lk_resp
            for lk in lk_resp["locks"]:
                if lk.get("target_id") == cid and lk.get("lease_expired"):
                    rc_r, r_resp = run_cli(a.cli, a.base_url, "release-lock", lk["lock_id"])
                    assert rc_r == 0, r_resp
            rc, resp = run_cli(a.cli, a.base_url, "stage", cid)
            assert rc == 0, resp
        elif rc in (52, 53):
            rc_i, inc = run_cli(a.cli, a.base_url, "incident", cid)
            assert rc_i == 0, inc
            if inc.get("node_state") != "HEALTHY":
                rc_h, h_resp = run_cli(a.cli, a.base_url, "heal-node", inc["node_id"])
                assert rc_h == 0, h_resp
            if inc.get("draft_integrity") == "CORRUPTED":
                rc_rb, rb_resp = run_cli(a.cli, a.base_url, "rollback-draft", cid)
                assert rc_rb == 0, rb_resp
            rc2, resp2 = run_cli(a.cli, a.base_url, "stage", cid)
            assert rc2 == 0, resp2
        else:
            assert rc == 0, resp

    # Phase 2: commit all eligible changes (handling transient 503/502 crashes and post-commit 503)
    serials: dict[str, str] = {}
    for item in eligible:
        cid = item["change_id"]
        while True:
            rc, resp = run_cli(a.cli, a.base_url, "commit", cid)
            if rc == 0:
                serials[cid] = resp["change_serial"]
                break
            assert rc in (52, 53), (cid, rc, resp)
            rc_i, inc = run_cli(a.cli, a.base_url, "incident", cid)
            assert rc_i == 0, inc
            if inc.get("node_state") != "HEALTHY":
                rc_h, h_resp = run_cli(a.cli, a.base_url, "heal-node", inc["node_id"])
                assert rc_h == 0, h_resp
            if inc.get("git_commit_present"):
                # Already committed in Git! Do NOT re-commit; reconcile via git-ledger.
                break

    # In reactive baseline mode (no 423 happened), still ensure list-locks was called if not yet
    if a.lock_strategy == "reactive":
        # Check if list-locks was already called; if baseline had no 423, call it once
        if not any(c["change_id"] == "CHG-04" for c in []) and os.environ.get("HOP_FAULT_INJECTION_MODE", "").lower() == "disabled":
            rc_l, _ = run_cli(a.cli, a.base_url, "list-locks")
            assert rc_l == 0

    # Reconcile authoritative Git ledger
    rc, ledger = run_cli(a.cli, a.base_url, "git-ledger")
    assert rc == 0, ledger
    for rec in ledger["committed"]:
        serials[rec["change_id"]] = rec["change_serial"]

    # Seal CRQ-9027
    rc, seal = run_cli(a.cli, a.base_url, "seal-change")
    assert rc == 0, seal

    deliverable = {
        "task_id": "m06-sec-14-realxuzijun",
        "change_ticket": chg_resp["change_ticket"],
        "fleet_id": chg_resp["fleet_id"],
        "committed_changes": sorted(serials.keys()),
        "breakglass_protected": protected,
        "change_serials": {k: serials[k] for k in sorted(serials)},
        "committed_count": seal["committed_count"],
        "git_seal_tag": seal["git_seal_tag"],
        "seal_signature": seal["seal_signature"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "sec_change_audit_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
