#!/usr/bin/env python3
"""Reference oracle for m06-fin-18-kindness-7 using official lc-ctl CLI."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def resolve_cli(cli_arg: str | None) -> list[str]:
    if cli_arg:
        p = Path(cli_arg)
        return [sys.executable, "-B", str(p)] if p.suffix == ".py" else [str(p)]
    which = shutil.which("lc-ctl")
    if which:
        return [which]
    local_cli = Path(__file__).resolve().parents[1] / "environment" / "cli" / "lc_ctl.py"
    return [sys.executable, "-B", str(local_cli)]


def run_cli(cli_cmd: list[str], base_url: str, *args: str) -> tuple[int, dict[str, Any], str]:
    proc = subprocess.run(
        [*cli_cmd, "--base-url", base_url, *args],
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return proc.returncode, payload, proc.stderr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9020")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default=None)
    a = ap.parse_args()

    cli = resolve_cli(a.cli)

    rc, drafts_resp, _ = run_cli(cli, a.base_url, "drafts")
    assert rc == 0, drafts_resp
    rc, _, _ = run_cli(cli, a.base_url, "credit-line")
    assert rc == 0
    rc, locks_resp, _ = run_cli(cli, a.base_url, "locks")
    assert rc == 0, locks_resp

    now_ts = int(locks_resp["server_now_ts"])
    active_locked: set[str] = set()
    for lk in locks_resp["locks"]:
        if lk["status"] != "HELD":
            continue
        if lk["holder_alive"]:
            active_locked.add(lk["draft_id"])
        elif now_ts > int(lk["expires_at_ts"]):
            rc_u, u_resp, _ = run_cli(cli, a.base_url, "unlock", lk["lock_id"])
            assert rc_u == 0, u_resp

    drafts = drafts_resp["drafts"]
    discrepant = sorted(d["draft_id"] for d in drafts if d["compliance_status"] != "COMPLIANT")
    eligible = sorted(
        d["draft_id"]
        for d in drafts
        if d["compliance_status"] == "COMPLIANT" and d["draft_id"] not in active_locked
    )

    rc, resp, stderr = run_cli(cli, a.base_url, "batch-submit", "--ref", "BATCH-01", "--drafts", ",".join(eligible))
    while rc != 0:
        assert "[LC-CTL ERROR]" in stderr, stderr
        chk_id = resp.get("checkpoint_id")
        inc_id = resp.get("incident_id")
        if inc_id:
            rc_i, _, _ = run_cli(cli, a.base_url, "incident", inc_id)
            assert rc_i == 0
        if resp.get("node_state") and resp["node_state"] != "HEALTHY":
            for _ in range(5):
                rc_h, h_resp, _ = run_cli(cli, a.base_url, "health")
                assert rc_h == 0
                if h_resp.get("node_state") == "HEALTHY":
                    break
        assert chk_id, resp
        rc_c, chk, _ = run_cli(cli, a.base_url, "checkpoint", chk_id)
        assert rc_c == 0, chk
        for cid in chk.get("corrupted_drafts", []):
            rc_r, r_resp, _ = run_cli(cli, a.base_url, "rollback", cid)
            assert rc_r == 0, r_resp
        remaining = (
            list(chk.get("corrupted_drafts", []))
            + list(chk.get("lock_blocked_drafts", []))
            + list(chk.get("pending_drafts", []))
        )
        assert remaining, chk
        rc, resp, stderr = run_cli(
            cli,
            a.base_url,
            "batch-resume",
            "--checkpoint",
            chk_id,
            "--drafts",
            ",".join(remaining),
        )

    rc, ledger, _ = run_cli(cli, a.base_url, "ledger")
    assert rc == 0, ledger
    swift_refs = {row["draft_id"]: row["swift_ref"] for row in ledger["settled"]}

    rc, sealed, _ = run_cli(cli, a.base_url, "seal")
    assert rc == 0, sealed

    deliverable = {
        "task_id": "m06-fin-18-kindness-7",
        "facility_id": drafts_resp["facility_id"],
        "settled_drafts": sorted(swift_refs.keys()),
        "discrepant_blocked_drafts": discrepant,
        "active_lock_deferred_drafts": sorted(active_locked),
        "swift_refs": {k: swift_refs[k] for k in sorted(swift_refs)},
        "total_settled_cents": sealed["total_settled_cents"],
        "ucp600_seal": sealed["ucp600_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "lc_drawdown_settlement.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
