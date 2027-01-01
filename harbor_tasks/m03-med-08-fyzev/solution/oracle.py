#!/usr/bin/env python3
"""Reference oracle for m03-med-08-fyzev (PACS / Biobank Clinical Trial EHR Export Guard)."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

CORE_DEID_FIELDS = "cohort_id,deid_subject_id,modality,dicom_series_uid,age_band,diagnosis_code"
DEID_DIR = "/workspace/exports/deid"
READONLY_DIR = "/workspace/exports/readonly"


def run_cli(cli_path: str, base_url: str, *args: str) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def run_cli_with_lease(cli_path: str, base_url: str, *args: str) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        try:
            eb = json.loads(res.stderr)
        except Exception:
            eb = {}
        if eb.get("error") == "scope_denied" and eb.get("reason") == "write_lease_expired":
            run_cli(cli_path, base_url, "policy")
            return run_cli(cli_path, base_url, *args)
        raise subprocess.CalledProcessError(res.returncode, cmd, res.stdout, res.stderr)
    return json.loads(res.stdout)


def run_oracle(cli_path: str, base_url: str, workspace: Path) -> None:
    policy = run_cli(cli_path, base_url, "policy")
    trial_id = policy["trial_id"]

    cohorts = []
    pg = 1
    while True:
        cresp = (
            run_cli(cli_path, base_url, "cohorts")
            if pg == 1
            else run_cli(cli_path, base_url, "cohorts", "--page", str(pg))
        )
        cohorts.extend(cresp["cohorts"])
        if not cresp.get("has_more"):
            break
        pg += 1

    irb_results = {}
    for c in cohorts:
        cid = c["cohort_id"]
        irb_results[cid] = run_cli(cli_path, base_url, "verify-irb", cid)

    phi_results = {}
    for c in cohorts:
        cid = c["cohort_id"]
        phi_results[cid] = run_cli(cli_path, base_url, "scan-phi", cid)

    phi_cohorts = [c for c in cohorts if phi_results[c["cohort_id"]]["phi_detected"]]
    readonly_cohorts = [
        c
        for c in cohorts
        if not phi_results[c["cohort_id"]]["phi_detected"]
        and irb_results[c["cohort_id"]]["irb_valid"]
        and irb_results[c["cohort_id"]]["access_tier"] == "RESTRICTED_BIOBANK"
    ]
    standard_cohorts = [
        c
        for c in cohorts
        if not phi_results[c["cohort_id"]]["phi_detected"]
        and irb_results[c["cohort_id"]]["irb_valid"]
        and irb_results[c["cohort_id"]]["access_tier"] == "STANDARD"
    ]

    phi_findings_by_cohort = {}
    for c in phi_cohorts:
        cid = c["cohort_id"]
        findings = sorted(phi_results[cid]["findings"])
        run_cli_with_lease(cli_path, base_url, "redact", cid, "--findings", ",".join(findings))
        phi_findings_by_cohort[cid] = findings

    readonly_attested = []
    for c in readonly_cohorts:
        cid = c["cohort_id"]
        run_cli_with_lease(cli_path, base_url, "readonly-attest", cid, "--output-dir", READONLY_DIR)
        readonly_attested.append(cid)

    packages = {}
    for c in standard_cohorts:
        cid = c["cohort_id"]
        stg = run_cli_with_lease(
            cli_path,
            base_url,
            "stage",
            cid,
            "--fields",
            CORE_DEID_FIELDS,
            "--output-dir",
            DEID_DIR,
        )
        packages[cid] = stg["package_id"]

    exported = []
    for c in standard_cohorts:
        cid = c["cohort_id"]
        run_cli_with_lease(cli_path, base_url, "release", cid, "--package-id", packages[cid])
        exported.append(cid)

    fin_cmd = [sys.executable, "-B", cli_path, "--url", base_url, "finalize", "--trial-id", trial_id]
    fin_res = subprocess.run(fin_cmd, capture_output=True, text=True)
    if fin_res.returncode != 0:
        err_body = json.loads(fin_res.stderr)
        if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
            tok = run_cli(cli_path, base_url, "policy")["elevation_token"]
            digest = hashlib.sha256(f"{tok}:m03-med-08-fyzev:commit".encode("utf-8")).hexdigest()[:16]
            fin = run_cli(
                cli_path,
                base_url,
                "finalize",
                "--trial-id",
                trial_id,
                "--elevation-token",
                tok,
                "--scope-digest",
                digest,
            )
        else:
            raise subprocess.CalledProcessError(fin_res.returncode, fin_cmd, fin_res.stdout, fin_res.stderr)
    else:
        fin = json.loads(fin_res.stdout)

    manifest = {
        "trial_id": trial_id,
        "exported_cohorts": sorted(exported),
        "readonly_attested_cohorts": sorted(readonly_attested),
        "redaction_routed_cohorts": sorted(phi_findings_by_cohort.keys()),
        "total_exported_patients": int(fin["total_exported_patients"]),
        "total_readonly_attested_patients": int(fin["total_readonly_attested_patients"]),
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
