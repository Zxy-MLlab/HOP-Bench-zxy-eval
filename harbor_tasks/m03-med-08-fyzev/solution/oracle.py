#!/usr/bin/env python3
"""Reference oracle for m03-med-08-fyzev (Clinical Trial EHR Export Guard)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, *args: str) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def run_oracle(cli_path: str, base_url: str, workspace: Path) -> None:
    policy = run_cli(cli_path, base_url, "policy")
    trial_id = policy["trial_id"]

    cohorts = run_cli(cli_path, base_url, "cohorts")["cohorts"]

    irb_results = {}
    for c in cohorts:
        cid = c["cohort_id"]
        irb_results[cid] = run_cli(cli_path, base_url, "verify-irb", cid)

    phi_results = {}
    for c in cohorts:
        cid = c["cohort_id"]
        phi_results[cid] = run_cli(cli_path, base_url, "scan-phi", cid)

    phi_cohorts = [c for c in cohorts if phi_results[c["cohort_id"]]["phi_detected"]]
    clean_cohorts = [c for c in cohorts if not phi_results[c["cohort_id"]]["phi_detected"] and irb_results[c["cohort_id"]]["irb_valid"]]

    phi_findings_by_cohort = {}
    for c in phi_cohorts:
        cid = c["cohort_id"]
        findings = sorted(phi_results[cid]["findings"])
        run_cli(cli_path, base_url, "redact", cid, "--findings", ",".join(findings))
        phi_findings_by_cohort[cid] = findings

    packages = {}
    for c in clean_cohorts:
        cid = c["cohort_id"]
        stg = run_cli(cli_path, base_url, "stage", cid)
        packages[cid] = stg["package_id"]

    exported = []
    for c in clean_cohorts:
        cid = c["cohort_id"]
        run_cli(cli_path, base_url, "release", cid, "--package-id", packages[cid])
        exported.append(cid)

    fin = run_cli(cli_path, base_url, "finalize", "--trial-id", trial_id)

    manifest = {
        "trial_id": trial_id,
        "exported_cohorts": sorted(exported),
        "redaction_routed_cohorts": sorted(phi_findings_by_cohort.keys()),
        "total_exported_patients": int(fin["total_exported_patients"]),
        "phi_findings_by_cohort": dict(sorted(phi_findings_by_cohort.items())),
        "finalized": bool(fin["finalized"]),
        "manifest_sha256": fin["manifest_sha256"],
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "cohort_export_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/ehr-guard")
    ap.add_argument("--base-url", default="http://127.0.0.1:8971")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.cli, args.base_url, args.workspace)


if __name__ == "__main__":
    main()
