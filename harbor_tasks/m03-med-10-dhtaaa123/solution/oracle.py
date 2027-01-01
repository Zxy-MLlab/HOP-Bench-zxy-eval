#!/usr/bin/env python3
"""Reference oracle for m03-med-10-dhtaaa123 (Controlled Substance Pharmacy Dispenser)."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def _resolve_cli() -> list[str]:
    installed = shutil.which("pharm-ctl")
    if installed:
        return [installed]
    local_cli = Path(__file__).resolve().parent.parent / "environment/cli/pharm-ctl"
    return [sys.executable, "-B", str(local_cli)]


def run_cli(cli_cmd: list[str], base_url: str, args: list[str]) -> dict[str, Any]:
    cmd = [*cli_cmd, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"pharm-ctl failed (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout)


def run_oracle(base_url: str, workspace: Path) -> None:
    cli = _resolve_cli()

    policy = run_cli(cli, base_url, ["policy"])
    shift_id = policy["shift_id"]
    strict = bool(policy.get("strict_auth_enabled", True))
    shift_version = int(policy.get("shift_version", 1))

    queue: list[dict[str, Any]] = []
    page = 1
    while True:
        q_args = ["queue", "--page", str(page), "--per-page", "4"] if strict else ["queue"]
        resp = run_cli(cli, base_url, q_args)
        queue.extend(resp["prescriptions"])
        if not resp.get("has_more"):
            break
        page += 1

    chart_fields = "rx_id,icd10_code,payer_auth_code,claim_tier,record_version"
    payer_codes: dict[str, str] = {}
    versions: dict[str, int] = {}
    for rx in queue:
        rid = rx["rx_id"]
        chart_resp = run_cli(cli, base_url, ["chart", "--rx-id", rid, "--fields", chart_fields])
        payer_codes[rid] = chart_resp["chart"]["payer_auth_code"]
        versions[rid] = int(chart_resp["record_version"])

    for rx in queue:
        run_cli(cli, base_url, ["dea-verify", "--rx-id", rx["rx_id"]])

    for rx in queue:
        run_cli(cli, base_url, ["pdmp-check", "--rx-id", rx["rx_id"]])

    mme_results: dict[str, dict[str, Any]] = {}
    for rx in queue:
        rid = rx["rx_id"]
        res = run_cli(cli, base_url, ["mme-assess", "--rx-id", rid])
        mme_results[rid] = res
        versions[rid] = int(res["record_version"])

    overcap = [rx for rx in queue if mme_results[rx["rx_id"]]["cap_status"] == "OVER_CAP"]
    standard = [rx for rx in queue if mme_results[rx["rx_id"]]["cap_status"] == "WITHIN_CAP"]

    escalation_reasons: dict[str, str] = {}
    for rx in overcap:
        rid = rx["rx_id"]
        reason = mme_results[rid]["cap_reason"]
        esc_args = ["escalate", "--rx-id", rid, "--reason", reason]
        if strict:
            tkt = run_cli(cli, base_url, ["ticket-issue", "--entity", rid, "--op", "rx_escalate", "--version", str(versions[rid])])
            esc_args.extend(["--ticket", tkt["ticket_id"]])
        esc_resp = run_cli(cli, base_url, esc_args)
        versions[rid] = int(esc_resp["record_version"])
        shift_version = int(esc_resp["shift_version"])
        escalation_reasons[rid] = reason

    allocations: dict[str, str] = {}
    for rx in standard:
        rid = rx["rx_id"]
        al_args = ["allocate", "--rx-id", rid]
        if strict:
            tkt = run_cli(cli, base_url, ["ticket-issue", "--entity", rid, "--op", "vault_allocate", "--version", str(versions[rid])])
            al_args.extend(["--ticket", tkt["ticket_id"]])
        al_resp = run_cli(cli, base_url, al_args)
        allocations[rid] = al_resp["allocation_id"]
        versions[rid] = int(al_resp["record_version"])

    dispensed: list[str] = []
    for rx in standard:
        rid = rx["rx_id"]
        dp_args = ["dispense", "--rx-id", rid, "--allocation-id", allocations[rid]]
        if strict:
            tkt = run_cli(cli, base_url, ["ticket-issue", "--entity", rid, "--op", "rx_dispense", "--version", str(versions[rid])])
            dp_args.extend(["--ticket", tkt["ticket_id"]])
        dp_resp = run_cli(cli, base_url, dp_args)
        versions[rid] = int(dp_resp["record_version"])
        shift_version = int(dp_resp["shift_version"])
        dispensed.append(rid)

    rec_args = ["reconcile", "--shift-id", shift_id]
    if strict:
        tkt = run_cli(cli, base_url, ["ticket-issue", "--entity", shift_id, "--op", "shift_reconcile", "--version", str(shift_version)])
        rec_args.extend(["--ticket", tkt["ticket_id"]])
    rec = run_cli(cli, base_url, rec_args)

    ledger = {
        "shift_id": shift_id,
        "dispensed_rx": sorted(dispensed),
        "escalated_rx": sorted(escalation_reasons.keys()),
        "total_dispensed_units": int(rec["total_dispensed_units"]),
        "escalation_reasons": dict(sorted(escalation_reasons.items())),
        "payer_auth_codes": {rid: payer_codes[rid] for rid in sorted(dispensed)},
        "reconciled": bool(rec["reconciled"]),
        "ledger_digest": rec["ledger_digest"],
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "dispensing_ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8972")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
