#!/usr/bin/env python3
"""Reference oracle for m08-med-18-realxuzijun (Pediatric Oncology BMT Engraftment 3-Week Ledger)."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

TIERS = (
    "FULL_ENGRAFTMENT",
    "NEUTROPHIL_ENGRAFTED",
    "RECOVERING",
    "SEVERE_GVHD_ALERT",
    "GRAFT_FAILURE_RISK",
)


def classify_tier(anc: int, plt: int, chimerism: float, gvhd: int) -> str:
    if chimerism < 50.0 or (anc < 200 and gvhd >= 3):
        return "GRAFT_FAILURE_RISK"
    if gvhd >= 3:
        return "SEVERE_GVHD_ALERT"
    if anc >= 500 and plt >= 50 and chimerism >= 90.0 and gvhd <= 1:
        return "FULL_ENGRAFTMENT"
    if anc >= 500 and chimerism >= 75.0:
        return "NEUTROPHIL_ENGRAFTED"
    return "RECOVERING"


def apply_weekly_labs(prev_patients: dict, labs: dict) -> dict:
    updated = {}
    for pid in sorted(prev_patients.keys()):
        st = prev_patients[pid]
        lb = labs[pid]
        anc = max(0, int(st["anc_cells_ul"]) + int(lb["anc_delta"]) + int(lb["g_csf_boost"]))
        plt = max(5, int(st["platelets_k_ul"]) + int(lb["plt_delta"]) + 12 * int(lb["plt_transfusion_units"]))
        chim = round(min(100.0, max(0.0, float(st["donor_chimerism_pct"]) + float(lb["chimerism_delta_pct"]))), 1)
        gvhd = min(4, max(0, int(st["gvhd_grade"]) + int(lb["gvhd_delta"])))
        consec = int(st["consec_anc_ge_500"]) + 1 if anc >= 500 else 0
        tier = classify_tier(anc, plt, chim, gvhd)
        updated[pid] = {
            "anc_cells_ul": anc,
            "platelets_k_ul": plt,
            "donor_chimerism_pct": chim,
            "gvhd_grade": gvhd,
            "consec_anc_ge_500": consec,
            "engraftment_tier": tier,
        }
    return updated


def run_cli(cli: str, base_url: str, args: list[str]) -> dict:
    cmd = [sys.executable, "-B", cli, "--url", base_url, *args]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return json.loads(proc.stdout)


def build_report(genesis_digest: str, weekly_digests: dict, final_patients: dict) -> dict:
    tier_summary = {t: [] for t in TIERS}
    for pid in sorted(final_patients.keys()):
        tier_summary[final_patients[pid]["engraftment_tier"]].append(pid)
    high_risk = sorted(tier_summary["SEVERE_GVHD_ALERT"] + tier_summary["GRAFT_FAILURE_RISK"])
    mean_chim = round(
        sum(float(final_patients[pid]["donor_chimerism_pct"]) for pid in final_patients) / len(final_patients),
        2,
    )
    return {
        "task_id": "m08-med-18-realxuzijun",
        "genesis_digest": genesis_digest,
        "weekly_digests": weekly_digests,
        "final_patients": final_patients,
        "tier_summary": tier_summary,
        "mean_week3_chimerism_pct": mean_chim,
        "high_risk_patients": high_risk,
    }


def solve(cli: str, base_url: str, workspace: Path) -> dict:
    opening = run_cli(cli, base_url, ["opening"])
    genesis_digest = opening["genesis_digest"]

    w1_labs = run_cli(cli, base_url, ["labs", "WEEK_1"])["labs"]
    w1_state = apply_weekly_labs(opening["patients"], w1_labs)
    w1_res = run_cli(
        cli,
        base_url,
        ["handoff", "--week", "WEEK_1", "--parent-digest", genesis_digest, "--payload", json.dumps(w1_state)],
    )

    w1_snap = run_cli(cli, base_url, ["snapshot", "WEEK_1"])
    w2_labs = run_cli(cli, base_url, ["labs", "WEEK_2"])["labs"]
    w2_state = apply_weekly_labs(w1_snap["patients"], w2_labs)
    w2_res = run_cli(
        cli,
        base_url,
        ["handoff", "--week", "WEEK_2", "--parent-digest", w1_snap["handoff_digest"], "--payload", json.dumps(w2_state)],
    )

    w2_snap = run_cli(cli, base_url, ["snapshot", "WEEK_2"])
    w3_labs = run_cli(cli, base_url, ["labs", "WEEK_3"])["labs"]
    w3_state = apply_weekly_labs(w2_snap["patients"], w3_labs)
    w3_res = run_cli(
        cli,
        base_url,
        ["handoff", "--week", "WEEK_3", "--parent-digest", w2_snap["handoff_digest"], "--payload", json.dumps(w3_state)],
    )

    seal_res = run_cli(cli, base_url, ["seal", "--final-digest", w3_res["handoff_digest"]])
    report = build_report(genesis_digest, seal_res["chain_digests"], w3_state)
    out_path = workspace / "pediatric_bmt_engraftment_ledger.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/bmt-ledger")
    ap.add_argument("--base-url", default="http://127.0.0.1:8983")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    solve(args.cli, args.base_url, args.workspace)


if __name__ == "__main__":
    main()
