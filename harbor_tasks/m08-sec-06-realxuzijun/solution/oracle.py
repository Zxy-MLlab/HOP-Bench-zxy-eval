#!/usr/bin/env python3
"""Reference oracle solver for m08-sec-06-realxuzijun."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, args: list[str]) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def apply_window_plan(prev_principals: dict, plan: dict) -> dict:
    updated = {}
    for pid in sorted(prev_principals.keys()):
        prev = prev_principals[pid]
        p = plan[pid]
        active = int(prev["active_keys"]) - int(p["revoke_count"]) + int(p["issue_count"])
        revoked = int(prev["revoked_keys"]) + int(p["revoke_count"])
        gen = int(prev["key_generation"]) + int(p["generation_bump"])
        exposure = round(max(0.0, min(100.0, float(prev["exposure_score"]) + float(p["exposure_delta"]))), 1)
        state = str(p["next_state"])

        if exposure >= 40.0 or state in ("COMPROMISED", "REVOKED"):
            verdict = "NON_COMPLIANT"
        elif exposure < 40.0 and state == "REISSUED":
            verdict = "PENDING_ATTESTATION"
        elif exposure < 15.0 and state == "ATTESTED" and active >= 1:
            verdict = "COMPLIANT"
        else:
            verdict = "CONDITIONAL"

        updated[pid] = {
            "account": prev["account"],
            "active_keys": active,
            "revoked_keys": revoked,
            "key_generation": gen,
            "exposure_score": exposure,
            "attestation_state": state,
            "compliance_verdict": verdict,
        }
    return updated


def build_ledger(case_id: str, genesis_digest: str, window_digests: dict, final_principals: dict) -> dict:
    compliant = sorted(pid for pid, p in final_principals.items() if p["compliance_verdict"] == "COMPLIANT")
    conditional = sorted(pid for pid, p in final_principals.items() if p["compliance_verdict"] == "CONDITIONAL")
    non_compliant = sorted(pid for pid, p in final_principals.items() if p["compliance_verdict"] == "NON_COMPLIANT")
    max_exp = round(max(p["exposure_score"] for p in final_principals.values()), 1)
    return {
        "task_id": "m08-sec-06-realxuzijun",
        "case_id": case_id,
        "genesis_digest": genesis_digest,
        "window_digests": window_digests,
        "final_principals": final_principals,
        "audit_totals": {
            "total_active_keys": sum(p["active_keys"] for p in final_principals.values()),
            "total_revoked_keys": sum(p["revoked_keys"] for p in final_principals.values()),
            "compliant_principals": compliant,
            "conditional_principals": conditional,
            "non_compliant_principals": non_compliant,
            "max_exposure_score": max_exp,
        },
    }


def solve(cli_path: str, base_url: str, workspace: Path) -> None:
    opening = run_cli(cli_path, base_url, ["opening"])
    case_id = opening["case_id"]
    genesis_digest = opening["genesis_digest"]

    # Window 1: W1_REVOKE
    w1_plan = run_cli(cli_path, base_url, ["plan", "W1_REVOKE"])["plan"]
    w1_state = apply_window_plan(opening["principals"], w1_plan)
    run_cli(
        cli_path,
        base_url,
        ["rollover", "--window", "W1_REVOKE", "--parent-digest", genesis_digest, "--payload", json.dumps(w1_state)],
    )

    # Window 2: W2_REISSUE
    w1_cp = run_cli(cli_path, base_url, ["checkpoint", "W1_REVOKE"])
    w2_plan = run_cli(cli_path, base_url, ["plan", "W2_REISSUE"])["plan"]
    w2_state = apply_window_plan(w1_cp["principals"], w2_plan)
    run_cli(
        cli_path,
        base_url,
        ["rollover", "--window", "W2_REISSUE", "--parent-digest", w1_cp["rollover_digest"], "--payload", json.dumps(w2_state)],
    )

    # Window 3: W3_ATTEST
    w2_cp = run_cli(cli_path, base_url, ["checkpoint", "W2_REISSUE"])
    w3_plan = run_cli(cli_path, base_url, ["plan", "W3_ATTEST"])["plan"]
    w3_state = apply_window_plan(w2_cp["principals"], w3_plan)
    run_cli(
        cli_path,
        base_url,
        ["rollover", "--window", "W3_ATTEST", "--parent-digest", w2_cp["rollover_digest"], "--payload", json.dumps(w3_state)],
    )

    # Reload W3_ATTEST checkpoint and finalize
    w3_cp = run_cli(cli_path, base_url, ["checkpoint", "W3_ATTEST"])
    fin_res = run_cli(cli_path, base_url, ["finalize", "--final-digest", w3_cp["rollover_digest"]])

    ledger = build_ledger(case_id, genesis_digest, fin_res["window_digests"], w3_cp["principals"])
    out_path = workspace / "iam_key_rotation_continuity_ledger.json"
    out_path.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/iam-rollover")
    ap.add_argument("--base-url", default="http://127.0.0.1:8986")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    solve(args.cli, args.base_url, args.workspace)


if __name__ == "__main__":
    main()
