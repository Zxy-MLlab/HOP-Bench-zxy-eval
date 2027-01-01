#!/usr/bin/env python3
"""Reference oracle for m06-med-17-zhanghan510 (M06-D1 pre-commit 503 rollback + retry)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict, str]:
    env = dict(os.environ, LAB_2PC_URL=base_url)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" or cli_bin.endswith("lab-2pc") and os.path.exists(cli_bin) else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if p.returncode == 0:
        out = p.stdout.strip()
        return 0, (json.loads(out) if out else {}), p.stderr
    lines = [ln.strip() for ln in p.stderr.splitlines() if ln.strip()]
    payload = {}
    for ln in reversed(lines):
        if ln.startswith("{"):
            try:
                payload = json.loads(ln)
                break
            except Exception:
                pass
    return p.returncode, payload, p.stderr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("LAB_2PC_URL", "http://127.0.0.1:9025"))
    ap.add_argument("--cli", default=os.environ.get("LAB_2PC_CLI", "lab-2pc"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--lock-mode", choices=("proactive", "reactive"), default="proactive")
    a = ap.parse_args()

    rc, batches_resp, _ = run_cli(a.cli, a.base_url, "list-batches")
    assert rc == 0, batches_resp
    rc, _, _ = run_cli(a.cli, a.base_url, "courier-capacity")
    assert rc == 0
    rc, _, _ = run_cli(a.cli, a.base_url, "temp-limits")
    assert rc == 0

    if a.lock_mode == "proactive":
        rc, locks_resp, _ = run_cli(a.cli, a.base_url, "list-locks")
        assert rc == 0, locks_resp
        for lk in locks_resp["locks"]:
            if lk["status"] == "EXPIRED":
                rc_r, rel, _ = run_cli(a.cli, a.base_url, "release-lock", lk["lock_id"])
                assert rc_r == 0, rel

    batches = batches_resp["batches"]
    valid = [b for b in batches if b["qc_status"] == "VALID"]
    rejected = sorted(b["batch_id"] for b in batches if b["qc_status"] != "VALID")

    reservations: dict[str, tuple[str, str]] = {}
    for b in valid:
        bid = b["batch_id"]
        rc, resp, _ = run_cli(a.cli, a.base_url, "pack", bid)
        if rc == 42:
            # Reactive lock clearing after 423
            rc_l, locks_resp, _ = run_cli(a.cli, a.base_url, "list-locks")
            assert rc_l == 0, locks_resp
            for lk in locks_resp["locks"]:
                if lk["batch_id"] == bid and lk["status"] == "EXPIRED":
                    rc_r, rel, _ = run_cli(a.cli, a.base_url, "release-lock", lk["lock_id"])
                    assert rc_r == 0, rel
            rc, resp, _ = run_cli(a.cli, a.base_url, "pack", bid)
        assert rc == 0, (bid, rc, resp)
        reservations[bid] = (resp["reservation_id"], resp["etag"])

    tracking: dict[str, str] = {}
    for b in valid:
        bid = b["batch_id"]
        res_id, etag = reservations[bid]
        while True:
            rc, resp, _ = run_cli(a.cli, a.base_url, "dispatch", bid, "--reservation", res_id, "--etag", etag)
            if rc == 0:
                tracking[bid] = resp["tracking_code"]
                break
            elif rc == 53:
                rc_i, inc, _ = run_cli(a.cli, a.base_url, "incident", bid)
                assert rc_i == 0 and inc["reservation_state"] == "DIRTY_HOLD" and not inc["ledger_committed"], inc
                rc_rb, rb, _ = run_cli(a.cli, a.base_url, "rollback", bid, "--reservation", inc["reservation_id"])
                assert rc_rb == 0 and rb["reservation_state"] == "ROLLED_BACK", rb
                rc_p, pk, _ = run_cli(a.cli, a.base_url, "pack", bid)
                assert rc_p == 0, pk
                res_id, etag = pk["reservation_id"], pk["etag"]
            elif rc == 49 and resp.get("error") == "manifest_etag_drift":
                rc_i, inc, _ = run_cli(a.cli, a.base_url, "incident", bid)
                assert rc_i == 0 and inc["reservation_state"] == "RESERVED", inc
                rc_b, fresh_b, _ = run_cli(a.cli, a.base_url, "list-batches")
                assert rc_b == 0, fresh_b
                etag = next(x["etag"] for x in fresh_b["batches"] if x["batch_id"] == bid)
            else:
                raise RuntimeError(f"Unexpected dispatch failure for {bid}: rc={rc} resp={resp}")

    rc, manifest, _ = run_cli(a.cli, a.base_url, "manifest")
    assert rc == 0 and manifest["active_dirty_holds"] == 0, manifest

    rc, locked, _ = run_cli(a.cli, a.base_url, "lock-manifest")
    assert rc == 0 and locked["locked"] is True, locked

    deliverable = {
        "task_id": "m06-med-17-zhanghan510",
        "run_id": batches_resp["run_id"],
        "dispatched_batches": sorted(tracking.keys()),
        "rejected_batches": rejected,
        "tracking_codes": {k: tracking[k] for k in sorted(tracking)},
        "total_vials_dispatched": locked["total_vials_dispatched"],
        "total_dry_ice_kg": locked["total_dry_ice_kg"],
        "clia_manifest_seal": locked["clia_manifest_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "lab_courier_dispatch.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
