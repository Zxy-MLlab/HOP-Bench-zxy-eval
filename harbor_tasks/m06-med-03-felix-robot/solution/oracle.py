#!/usr/bin/env python3
"""Reference oracle for m06-med-03-felix-robot (Radiology Contrast-Agent 2PC Dispatch)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_cmd: list[str], base_url: str, args: list[str]) -> tuple[int, dict[str, Any]]:
    cmd = [*cli_cmd, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    # Parse structured JSON payload from stderr (last line)
    err_lines = [ln for ln in proc.stderr.splitlines() if ln.strip()]
    err_obj: dict[str, Any] = {}
    for ln in reversed(err_lines):
        if ln.startswith("{"):
            try:
                err_obj = json.loads(ln)
                break
            except Exception:
                pass
    return proc.returncode, err_obj


def resolve_cli_cmd(cli_path: str | None) -> list[str]:
    if cli_path:
        return [sys.executable, "-B", cli_path]
    found = shutil.which("rad-cli")
    if found:
        return [found]
    local_cli = Path(__file__).resolve().parents[1] / "environment" / "cli" / "rad_cli.py"
    if local_cli.is_file():
        return [sys.executable, "-B", str(local_cli)]
    raise RuntimeError("rad-cli not found")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("RAD_BASE_URL", "http://127.0.0.1:9022"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default=None)
    ap.add_argument(
        "--reactive-lock",
        action="store_true",
        help="Trigger 423 on locked order before inspecting and reclaiming expired lock.",
    )
    a = ap.parse_args()
    cli = resolve_cli_cmd(a.cli_path)

    # 1. Fetch authoritative live queue & vault (ignore potentially drifted static handover)
    rc, orders_resp = run_cli(cli, a.base_url, ["orders"])
    assert rc == 0, orders_resp
    rc, _vault = run_cli(cli, a.base_url, ["vault"])
    assert rc == 0, _vault

    orders = orders_resp["orders"]
    cleared = [o for o in orders if o["clearance_status"] == "CLEARED"]
    blocked = sorted(o["order_id"] for o in orders if o["clearance_status"] != "CLEARED")

    reclaimed_locks: list[str] = []

    def inspect_and_reclaim_expired_locks() -> None:
        rc_lk, locks_resp = run_cli(cli, a.base_url, ["locks"])
        assert rc_lk == 0, locks_resp
        for lk in locks_resp.get("locks", []):
            is_expired = (not lk.get("holder_alive", True)) and (
                int(lk.get("elapsed_sec", 0)) > int(lk.get("lease_ttl_sec", 0))
            )
            if is_expired:
                rc_r, rec_resp = run_cli(cli, a.base_url, ["lock-reclaim", lk["lock_id"]])
                assert rc_r == 0, rec_resp
                reclaimed_locks.append(lk["lock_id"])

    if not a.reactive_lock:
        # Proactive lock inspection & expired-only reclaim (never hits 423)
        inspect_and_reclaim_expired_locks()

    # 2. Phase 1: Allocate syringes for all live CLEARED orders
    for o in cleared:
        oid = o["order_id"]
        rc_a, resp_a = run_cli(cli, a.base_url, ["allocate", oid])
        if rc_a == 23:  # HTTP 423 bay_lock_held
            inc_id = resp_a.get("incident_id")
            if inc_id:
                rc_i, _ = run_cli(cli, a.base_url, ["incident", inc_id])
                assert rc_i == 0
            inspect_and_reclaim_expired_locks()
            rc_a2, resp_a2 = run_cli(cli, a.base_url, ["allocate", oid])
            assert rc_a2 == 0, resp_a2
        else:
            assert rc_a == 0, resp_a

    # 3. Phase 2: Dispatch with objective incident telemetry & idempotent recovery
    tickets: dict[str, str] = {}
    need_reconcile = False
    for o in cleared:
        oid = o["order_id"]
        ver = str(o["version"])
        while True:
            rc_d, resp_d = run_cli(cli, a.base_url, ["dispatch", oid, "--version", ver])
            if rc_d == 0:
                tickets[oid] = resp_d["dispatch_ticket"]
                break
            inc_id = resp_d.get("incident_id")
            if inc_id:
                rc_i, tele = run_cli(cli, a.base_url, ["incident", inc_id])
                assert rc_i == 0, tele
                if tele.get("db_write_state") == "COMMITTED" or tele.get("ledger_row_present"):
                    need_reconcile = True
                    break
                if tele.get("db_write_state") == "ROLLED_BACK" and rc_d == 53:
                    continue
            raise RuntimeError(f"Unhandled dispatch failure for {oid}: rc={rc_d} resp={resp_d}")

    if need_reconcile:
        rc_l, ledger = run_cli(cli, a.base_url, ["dispatched"])
        assert rc_l == 0, ledger
        for row in ledger["dispatched"]:
            tickets[row["order_id"]] = row["dispatch_ticket"]

    # 4. Close morning queue and emit final deliverable
    rc_c, closed = run_cli(cli, a.base_url, ["close-queue"])
    assert rc_c == 0, closed

    report = {
        "task_id": "m06-med-03-felix-robot",
        "queue_id": orders_resp["queue_id"],
        "dispatched_orders": sorted(tickets.keys()),
        "renal_blocked_orders": blocked,
        "dispatch_tickets": {k: tickets[k] for k in sorted(tickets)},
        "reclaimed_locks": sorted(reclaimed_locks),
        "total_volume_ml": closed["total_volume_ml"],
        "ris_seal": closed["ris_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "contrast_dispatch_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
