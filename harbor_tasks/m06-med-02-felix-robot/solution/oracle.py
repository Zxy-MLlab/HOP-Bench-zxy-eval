#!/usr/bin/env python3
"""Reference oracle for m06-med-02-felix-robot using thin CLI chemo-2pc."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, env: dict, *args: str) -> tuple[int, dict]:
    cmd = [sys.executable, "-B", cli_path, *args] if cli_path.endswith("chemo-2pc") else [cli_path, *args]
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9021")
    ap.add_argument("--cli-path", default="/usr/local/bin/chemo-2pc")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    env = dict(os.environ)
    env["CHEMO_2PC_URL"] = a.base_url

    rc, q = run_cli(a.cli_path, env, "list-orders")
    assert rc == 0
    rc, _ = run_cli(a.cli_path, env, "hood-status")
    assert rc == 0

    orders = q["orders"]
    cleared = [o for o in orders if o["clinical_status"] == "CLEARED"]
    blocked = sorted(o["order_id"] for o in orders if o["clinical_status"] != "CLEARED")

    for o in cleared:
        rc, _ = run_cli(a.cli_path, env, "lock-vial", o["order_id"])
        assert rc == 0

    barcodes: dict[str, str] = {}
    need_reconcile = False
    for o in cleared:
        oid = o["order_id"]
        etag = str(o.get("etag", "v1"))
        rc, resp = run_cli(a.cli_path, env, "dispense", oid, "--etag", etag)
        if rc == 0:
            barcodes[oid] = resp["bag_barcode"]
        elif rc == 53:
            need_reconcile = True
            rc2, resp2 = run_cli(a.cli_path, env, "dispense", oid, "--etag", etag)
            assert rc2 == 0, resp2
            barcodes[oid] = resp2["bag_barcode"]
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            rc_r, fresh_q = run_cli(a.cli_path, env, "list-orders")
            assert rc_r == 0, fresh_q
            new_etag = next(str(x["etag"]) for x in fresh_q["orders"] if x["order_id"] == oid)
            rc2, resp2 = run_cli(a.cli_path, env, "dispense", oid, "--etag", new_etag)
            assert rc2 == 0, resp2
            barcodes[oid] = resp2["bag_barcode"]
        elif rc == 54:
            need_reconcile = True
        else:
            raise RuntimeError(f"Unexpected dispense rc={rc} for {oid}: {resp}")

    if need_reconcile:
        rc, log = run_cli(a.cli_path, env, "dispense-log")
        assert rc == 0, log
        for row in log["dispensed"]:
            barcodes[row["order_id"]] = row["bag_barcode"]

    rc, signed = run_cli(a.cli_path, env, "sign-shift")
    assert rc == 0

    manifest = {
        "task_id": "m06-med-02-felix-robot",
        "shift_id": q["shift_id"],
        "dispensed_orders": sorted(barcodes.keys()),
        "contraindicated_orders": blocked,
        "bag_barcodes": {k: barcodes[k] for k in sorted(barcodes)},
        "total_dose_mg": signed["total_dose_mg"],
        "pharmacy_seal": signed["pharmacy_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "chemo_dispense_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
