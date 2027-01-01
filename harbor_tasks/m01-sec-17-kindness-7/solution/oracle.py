#!/usr/bin/env python3
"""Reference oracle solution for m01-sec-17-kindness-7.

Drives the 5-wave Controlled Blueprint Revision & Loaned Copy Recall workflow
exclusively through the official CLI `bpr-ctl` and writes
`/workspace/blueprint_recall_report.json`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_path() -> list[str]:
    installed = Path("/usr/local/bin/bpr-ctl")
    if installed.is_file():
        return [str(installed)]
    local = Path(__file__).resolve().parents[1] / "environment" / "cli" / "bpr-ctl"
    return [sys.executable, "-B", str(local)]


def bpr(*args: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    cmd = _cli_path() + list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"bpr-ctl {' '.join(args)} failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def poll_until_cleared(ticket_id: str, rerouted_loans: set[str], env: dict[str, str] | None = None) -> dict[str, Any]:
    while True:
        res = bpr("queue-poll", "--ticket-id", ticket_id, env=env)
        st = res["status"]
        if st == "CLEARED":
            return res
        if st == "STALLED":
            rerouted_loans.add(res["loan_id"])
            bpr("queue-reroute", "--ticket-id", ticket_id, "--channel", "BACKUP-VAULT-B", env=env)


def run_oracle(workspace: Path = Path("/workspace"), env: dict[str, str] | None = None) -> dict[str, Any]:
    bpr("health", env=env)
    bpr("rules", env=env)

    ledger: dict[str, dict[str, Any]] = {}
    receipts: dict[str, str] = {}
    effective_qty: dict[str, int] = {}
    original_qty: dict[str, int] = {}
    amended_loans: dict[str, dict[str, int]] = {}
    rerouted_loans: set[str] = set()

    for wave in range(1, 6):
        manifest = bpr("manifest", "--wave", str(wave), env=env)
        obs = manifest["obsolete_revisions"]

        # Record ALL loans (including out-of-scope) into cross-wave ledger before wave archives
        for loan in manifest["loans"]:
            lid = loan["loan_id"]
            eff = int(loan["issued_qty"]) - int(loan["returned_prior"]) - int(loan["shred_dual_signed"])
            ledger[lid] = {
                "blueprint_id": loan["blueprint_id"],
                "rev": loan["rev"],
                "dept": loan["dept"],
                "eff_qty": eff,
            }
            if loan["rev"] in obs.get(loan["blueprint_id"], []):
                tkt = bpr("enqueue-recall", "--loan-id", lid, "--expected-qty", str(eff), env=env)
                cleared = poll_until_cleared(tkt["ticket_id"], rerouted_loans, env=env)
                conf = bpr(
                    "confirm-recall",
                    "--ticket-id",
                    tkt["ticket_id"],
                    "--clearance-token",
                    cleared["clearance_token"],
                    env=env,
                )
                receipts[lid] = conf["receipt_id"]
                original_qty[lid] = eff
                effective_qty[lid] = eff

        # Handle retroactive recalls & receipt amendments using cross-wave ledger
        for notice in manifest.get("retro_notices", []):
            lid = notice["loan_id"]
            kind = notice["kind"]
            if kind == "RETRO_RECALL":
                info = ledger[lid]
                tkt = bpr(
                    "retro-recall",
                    "--loan-id",
                    lid,
                    "--dept",
                    info["dept"],
                    "--qty",
                    str(info["eff_qty"]),
                    env=env,
                )
                cleared = poll_until_cleared(tkt["ticket_id"], rerouted_loans, env=env)
                conf = bpr(
                    "confirm-recall",
                    "--ticket-id",
                    tkt["ticket_id"],
                    "--clearance-token",
                    cleared["clearance_token"],
                    env=env,
                )
                receipts[lid] = conf["receipt_id"]
                original_qty[lid] = info["eff_qty"]
                effective_qty[lid] = info["eff_qty"]
            elif kind == "RECEIPT_AMENDMENT":
                delta = int(notice["delta_qty"])
                orig = original_qty[lid]
                adj = orig + delta
                bpr(
                    "amend-receipt",
                    "--loan-id",
                    lid,
                    "--prior-receipt",
                    receipts[lid],
                    "--adjusted-qty",
                    str(adj),
                    env=env,
                )
                effective_qty[lid] = adj
                amended_loans[lid] = {
                    "original_qty": orig,
                    "adjusted_qty": adj,
                    "delta_qty": delta,
                }

        st = bpr("status", env=env)
        if wave < 5:
            bpr("advance", env=env)
        else:
            if not st.get("vault_seal_ready"):
                raise RuntimeError(f"Expected vault_seal_ready at wave 5, got {st}")
            bpr("seal", env=env)

    final_st = bpr("status", env=env)
    totals_by_blueprint: dict[str, int] = {}
    totals_by_dept: dict[str, int] = {}
    for lid, qty in effective_qty.items():
        bp = ledger[lid]["blueprint_id"]
        dept = ledger[lid]["dept"]
        totals_by_blueprint[bp] = totals_by_blueprint.get(bp, 0) + qty
        totals_by_dept[dept] = totals_by_dept.get(dept, 0) + qty

    report = {
        "final_classification": final_st["classification_level"],
        "sealed_wave": final_st["sealed_wave"],
        "recalled_copies": dict(sorted(effective_qty.items())),
        "totals_by_blueprint": dict(sorted(totals_by_blueprint.items())),
        "totals_by_dept": dict(sorted(totals_by_dept.items())),
        "amended_loans": dict(sorted(amended_loans.items())),
        "rerouted_loans": sorted(rerouted_loans),
        "total_recalled": sum(effective_qty.values()),
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "blueprint_recall_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report


if __name__ == "__main__":
    ws = Path(os.getenv("HOP_WORKSPACE", "/workspace"))
    run_oracle(workspace=ws)
