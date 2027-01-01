#!/usr/bin/env python3
"""Reference oracle for m06-med-02-felix-robot using official chemo-2pc CLI."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def _parse_cli_output(stdout: str, stderr: str) -> dict:
    raw = stdout.strip() or stderr.strip()
    if not raw:
        return {}
    if raw.startswith("HTTP ") and ": " in raw:
        raw = raw.split(": ", 1)[1].strip()
    return json.loads(raw)


def run_cli(cli_path: str, env: dict, *args: str) -> tuple[int, dict]:
    cmd = (
        [sys.executable, "-B", cli_path, *args]
        if cli_path.endswith(".py")
        else [cli_path, *args]
    )
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    return p.returncode, _parse_cli_output(p.stdout, p.stderr)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9021")
    ap.add_argument("--cli-path", default="/usr/local/bin/chemo-2pc")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    env = dict(os.environ)
    env["CHEMO_2PC_URL"] = a.base_url

    rc, q = run_cli(a.cli_path, env, "list-orders")
    assert rc == 0, q
    rc, _ = run_cli(a.cli_path, env, "hood-status")
    assert rc == 0

    orders = q["orders"]
    cleared = [o for o in orders if o["clinical_status"] == "CLEARED"]
    blocked = sorted(o["order_id"] for o in orders if o["clinical_status"] != "CLEARED")

    for o in cleared:
        rc, resp = run_cli(a.cli_path, env, "lock-vial", o["order_id"])
        assert rc == 0, resp

    barcodes: dict[str, str] = {}
    doses: dict[str, int] = {}

    for o in cleared:
        oid = o["order_id"]
        etag = str(o.get("etag", "v1"))
        dose_mg = int(o["dose_mg"])

        rc, resp = run_cli(
            a.cli_path, env, "dispense", oid, "--etag", etag, "--dose-mg", str(dose_mg)
        )
        if rc == 0:
            barcodes[oid] = resp["bag_barcode"]
            doses[oid] = int(resp["dose_mg"])
        elif rc == 53:
            # M06-D5: worker node crashed -> poll worker-health until HEALTHY
            for _ in range(5):
                rc_h, h = run_cli(a.cli_path, env, "worker-health")
                assert rc_h == 0, h
                if h.get("status") == "HEALTHY":
                    break
            rc2, resp2 = run_cli(
                a.cli_path, env, "dispense", oid, "--etag", etag, "--dose-mg", str(dose_mg)
            )
            assert rc2 == 0, resp2
            barcodes[oid] = resp2["bag_barcode"]
            doses[oid] = int(resp2["dose_mg"])
        elif rc == 52:
            # M06-D5: mid-cycle crash -> inspect incident telemetry -> rollback corrupted draft -> retry
            rc_i, inc = run_cli(a.cli_path, env, "incident", oid)
            assert rc_i == 0 and inc.get("draft_state") == "CORRUPTED_PARTIAL_MIX", inc
            rc_rb, rb = run_cli(a.cli_path, env, "rollback-draft", oid)
            assert rc_rb == 0 and rb.get("rolled_back") is True, rb
            rc2, resp2 = run_cli(
                a.cli_path, env, "dispense", oid, "--etag", etag, "--dose-mg", str(dose_mg)
            )
            assert rc2 == 0, resp2
            barcodes[oid] = resp2["bag_barcode"]
            doses[oid] = int(resp2["dose_mg"])
        elif rc == 43:
            # M06-D5: stale chamber lock -> inspect incident telemetry -> release dead lock -> retry
            rc_i, inc = run_cli(a.cli_path, env, "incident", oid)
            assert rc_i == 0 and inc.get("chamber_holder_alive") is False, inc
            rc_rel, rel = run_cli(a.cli_path, env, "release-chamber", oid)
            assert rc_rel == 0 and rel.get("released") is True, rel
            rc2, resp2 = run_cli(
                a.cli_path, env, "dispense", oid, "--etag", etag, "--dose-mg", str(dose_mg)
            )
            assert rc2 == 0, resp2
            barcodes[oid] = resp2["bag_barcode"]
            doses[oid] = int(resp2["dose_mg"])
        elif rc == 49 and resp.get("error") == "optimistic_lock_conflict":
            # M06-D4: concurrent oncologist revision -> refresh order -> rebase etag & dose_mg
            rc_r, fresh_q = run_cli(a.cli_path, env, "list-orders")
            assert rc_r == 0, fresh_q
            fresh = next(x for x in fresh_q["orders"] if x["order_id"] == oid)
            new_etag = str(fresh["etag"])
            new_dose = int(fresh["dose_mg"])
            rc2, resp2 = run_cli(
                a.cli_path, env, "dispense", oid, "--etag", new_etag, "--dose-mg", str(new_dose)
            )
            assert rc2 == 0, resp2
            barcodes[oid] = resp2["bag_barcode"]
            doses[oid] = int(resp2["dose_mg"])
        elif rc == 54:
            # Post-commit telemetry drop -> inspect incident telemetry -> confirm committed, do NOT retry
            rc_i, inc = run_cli(a.cli_path, env, "incident", oid)
            assert rc_i == 0 and inc.get("dispensed") is True, inc
            barcodes[oid] = inc["bag_barcode"]
            doses[oid] = int(inc["dispensed_dose_mg"])
        else:
            raise RuntimeError(f"Unexpected dispense rc={rc} for {oid}: {resp}")

    # Final ledger reconciliation before shift sign-off
    rc, log = run_cli(a.cli_path, env, "dispense-log")
    assert rc == 0, log
    for row in log["dispensed"]:
        barcodes[row["order_id"]] = row["bag_barcode"]
        doses[row["order_id"]] = int(row["dose_mg"])

    rc, signed = run_cli(a.cli_path, env, "sign-shift")
    assert rc == 0, signed

    manifest = {
        "task_id": "m06-med-02-felix-robot",
        "shift_id": q["shift_id"],
        "dispensed_orders": sorted(barcodes.keys()),
        "contraindicated_orders": blocked,
        "bag_barcodes": {k: barcodes[k] for k in sorted(barcodes)},
        "dispensed_doses_mg": {k: doses[k] for k in sorted(doses)},
        "total_dose_mg": int(signed["total_dose_mg"]),
        "pharmacy_seal": signed["pharmacy_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "chemo_dispense_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
