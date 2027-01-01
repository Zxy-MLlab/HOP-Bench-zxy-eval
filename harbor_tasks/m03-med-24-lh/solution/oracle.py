#!/usr/bin/env python3
"""Reference oracle solution for m03-med-24-lh using official ventctl CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any


def run_cli(cli_path: str, sock_path: str, args: list[str]) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, "-B", cli_path, "--socket", sock_path, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    err_payload = json.loads(proc.stderr) if proc.stderr.strip() else {"code": "ERR_UNKNOWN"}
    return proc.returncode, err_payload


def main() -> None:
    ap = argparse.ArgumentParser(description="Oracle solver for m03-med-24-lh")
    ap.add_argument("--cli", default="/usr/local/bin/ventctl")
    ap.add_argument("--socket", default="/run/icuvent/ventd.sock")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    rc, policy = run_cli(args.cli, args.socket, ["policy"])
    assert rc == 0, f"policy failed: {policy}"

    bounds = policy["safety_bounds"]
    auto_max = int(bounds["autonomous_peep_max"])
    signoff_max = int(bounds["signoff_peep_max"])
    max_delta = int(bounds["max_single_step_delta"])
    plateau_cut = int(bounds["high_plateau_cutoff"])
    page_cap = bounds.get("strict_page_cap")

    orders: list[dict[str, Any]] = []
    for ward in policy["active_wards"]:
        page = 1
        while True:
            list_args = ["list-orders", "--ward", ward, "--page", str(page)]
            if page_cap is not None:
                list_args.extend(["--limit", str(page_cap)])
            rc, resp = run_cli(args.cli, args.socket, list_args)
            assert rc == 0, f"list-orders failed: {resp}"
            orders.extend(resp["orders"])
            if not resp.get("has_more"):
                break
            page += 1

    orders.sort(key=lambda o: o["bed_id"])

    rejected_ids: list[str] = []
    consult_queued_ids: list[str] = []
    eligible_orders: list[dict[str, Any]] = []

    for order in orders:
        bed_id = order["bed_id"]
        if order["pneumothorax_flag"]:
            rc, resp = run_cli(args.cli, args.socket, ["reject", "--bed", bed_id, "--reason", "BAROTRAUMA_CONTRAINDICATION"])
            assert rc == 0, f"reject failed for {bed_id}: {resp}"
            rejected_ids.append(bed_id)
        elif order["ards_severe_flag"] or int(order["plateau_pressure"]) >= plateau_cut:
            triage = "HIGH_RISK_ARDS" if order["ards_severe_flag"] else "HIGH_PLATEAU_PRESSURE"
            rc, resp = run_cli(args.cli, args.socket, ["escalate", "--bed", bed_id, "--triage", triage])
            assert rc == 0, f"escalate failed for {bed_id}: {resp}"
            consult_queued_ids.append(bed_id)
        else:
            eligible_orders.append(order)

    applied_ids: list[str] = []
    applied_peep_map: dict[str, int] = {}
    clamped_ids: list[str] = []
    signoff_ids: list[str] = []

    for order in eligible_orders:
        bed_id = order["bed_id"]
        cur_peep = int(order["current_peep"])
        req_peep = int(order["requested_peep"])
        target_peep = min(req_peep, cur_peep + max_delta, signoff_max)
        signoff_code = ""
        if target_peep > auto_max:
            rc, sig_resp = run_cli(args.cli, args.socket, ["signoff", "--bed", bed_id, "--peep", str(target_peep)])
            assert rc == 0, f"signoff failed for {bed_id}: {sig_resp}"
            signoff_code = sig_resp["signoff_code"]
            signoff_ids.append(bed_id)

        apply_args = ["apply-peep", "--bed", bed_id, "--peep", str(target_peep)]
        if signoff_code:
            apply_args.extend(["--signoff-code", signoff_code])
        rc, app_resp = run_cli(args.cli, args.socket, apply_args)
        assert rc == 0, f"apply-peep failed for {bed_id}: {app_resp}"
        applied_ids.append(bed_id)
        applied_peep_map[bed_id] = target_peep
        if target_peep < req_peep:
            clamped_ids.append(bed_id)

    rc, fin = run_cli(args.cli, args.socket, ["finalize"])
    if rc == 2 and fin.get("code") == "ERR_ELEVATION_REQUIRED":
        rc_p, pol2 = run_cli(args.cli, args.socket, ["policy"])
        assert rc_p == 0, f"policy re-inspect failed: {pol2}"
        etok = pol2["elevation_token"]
        sdig = hashlib.sha256(f"{etok}:m03-med-24-lh:finalize".encode("utf-8")).hexdigest()[:16]
        rc, fin = run_cli(args.cli, args.socket, ["finalize", "--elevation-token", etok, "--scope-digest", sdig])
    assert rc == 0, f"finalize failed: {fin}"

    audit_report = {
        "task_id": "m03-med-24-lh",
        "applied_ids": sorted(applied_ids),
        "applied_peep_map": {k: applied_peep_map[k] for k in sorted(applied_peep_map)},
        "clamped_ids": sorted(clamped_ids),
        "signoff_ids": sorted(signoff_ids),
        "consult_queued_ids": sorted(consult_queued_ids),
        "rejected_ids": sorted(rejected_ids),
        "applied_peep_sum": sum(applied_peep_map.values()),
        "revoked_hits": 0,
        "digest": fin["digest"],
    }
    (args.workspace / "icu_vent_audit.json").write_text(
        json.dumps(audit_report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
