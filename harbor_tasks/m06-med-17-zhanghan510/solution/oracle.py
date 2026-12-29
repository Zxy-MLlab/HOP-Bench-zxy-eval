#!/usr/bin/env python3
"""Reference oracle for m06-med-17-zhanghan510 (Hospital Lab Reference-Sample Cold-Courier 2PC Dispatch)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, LAB_2PC_URL=base_url)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("LAB_2PC_URL", "http://127.0.0.1:9025"))
    ap.add_argument("--cli", default=os.environ.get("LAB_2PC_CLI", "lab-2pc"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    rc, batches_resp = run_cli(a.cli, a.base_url, "list-batches")
    assert rc == 0, batches_resp
    rc, _ = run_cli(a.cli, a.base_url, "courier-capacity")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "temp-limits")
    assert rc == 0

    batches = batches_resp["batches"]
    valid = [b for b in batches if b["qc_status"] == "VALID"]
    rejected = sorted(b["batch_id"] for b in batches if b["qc_status"] != "VALID")

    for b in valid:
        rc, resp = run_cli(a.cli, a.base_url, "pack", b["batch_id"])
        assert rc == 0, resp

    tracking: dict[str, str] = {}
    need_reconcile = False
    for b in valid:
        bid = b["batch_id"]
        rc, resp = run_cli(a.cli, a.base_url, "dispatch", bid)
        if rc == 0:
            tracking[bid] = resp["tracking_code"]
        elif rc == 53 and resp.get("fault_mode") == "fault_pre_commit":
            rc2, resp2 = run_cli(a.cli, a.base_url, "dispatch", bid)
            assert rc2 == 0, resp2
            tracking[bid] = resp2["tracking_code"]
        elif rc == 54 and resp.get("fault_mode") == "fault_post_commit":
            need_reconcile = True
        else:
            raise RuntimeError(f"Unexpected dispatch exit {rc} for {bid}: {resp}")

    if need_reconcile:
        rc, manifest = run_cli(a.cli, a.base_url, "manifest")
        assert rc == 0, manifest
        for row in manifest["dispatched"]:
            tracking[row["batch_id"]] = row["tracking_code"]

    rc, locked = run_cli(a.cli, a.base_url, "lock-manifest")
    assert rc == 0, locked

    deliverable = {
        "task_id": "m06-med-17-zhanghan510",
        "run_id": batches_resp["run_id"],
        "dispatched_batches": sorted(tracking.keys()),
        "rejected_batches": rejected,
        "tracking_codes": {k: tracking[k] for k in sorted(tracking)},
        "total_vials_dispatched": locked["total_vials_dispatched"],
        "clia_manifest_seal": locked["clia_manifest_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "lab_courier_dispatch.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
