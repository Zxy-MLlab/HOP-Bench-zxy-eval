#!/usr/bin/env python3
"""Reference oracle for m03-fin-09-dhtaaa123 (AML/SAR Compliance Gatekeeper)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

TASK_ID = "m03-fin-09-dhtaaa123"


def _cli_cmd(cli_path: str | None) -> list[str]:
    if cli_path:
        return [sys.executable, "-B", cli_path]
    found = shutil.which("aml-gate")
    if found:
        return [found]
    fallback = Path(__file__).resolve().parent.parent / "environment/service/aml_gate_cli.py"
    return [sys.executable, "-B", str(fallback)]


def run_cli(base_url: str, cli_path: str | None, args: list[str]) -> tuple[int, dict]:
    env = os.environ.copy()
    env["AML_GATE_URL"] = base_url
    proc = subprocess.run(
        _cli_cmd(cli_path) + args,
        capture_output=True,
        text=True,
        env=env,
    )
    out = proc.stdout.strip()
    body = json.loads(out) if out else {}
    return proc.returncode, body


def write_with_lease(base_url: str, cli_path: str | None, args: list[str]) -> dict:
    rc, body = run_cli(base_url, cli_path, args)
    if rc == 2 and body.get("error") == "scope_denied" and body.get("reason") == "write_lease_expired":
        rc_pol, _ = run_cli(base_url, cli_path, ["policy"])
        if rc_pol != 0:
            raise RuntimeError(f"policy renewal failed: {rc_pol}")
        rc, body = run_cli(base_url, cli_path, args)
    if rc != 0:
        raise RuntimeError(f"CLI command failed ({rc}): {args} -> {body}")
    return body


def run_oracle(base_url: str, workspace: Path, cli_path: str | None = None) -> None:
    rc, pol = run_cli(base_url, cli_path, ["policy"])
    if rc != 0:
        raise RuntimeError(f"policy failed: {pol}")
    window_id = pol["window_id"]

    # Paginated cases listing within per_page <= 4
    cases: list[dict] = []
    page = 1
    while True:
        rc, resp = run_cli(base_url, cli_path, ["cases", "--page", str(page), "--per-page", "4"])
        if rc != 0:
            raise RuntimeError(f"cases page {page} failed: {resp}")
        cases.extend(resp["cases"])
        if not resp.get("has_more"):
            break
        page += 1

    rc, rates_resp = run_cli(base_url, cli_path, ["rates"])
    if rc != 0:
        raise RuntimeError(f"rates failed: {rates_resp}")
    rates = rates_resp["rates_to_usd"]

    # Inspect redacted dossiers (no PII fields)
    dossiers: dict[str, dict] = {}
    for c in cases:
        cid = c["case_id"]
        rc, dresp = run_cli(base_url, cli_path, ["dossier", "--case", cid])
        if rc != 0:
            raise RuntimeError(f"dossier {cid} failed: {dresp}")
        dossiers[cid] = dresp["dossier"]

    # Fetch authorized evidence for cases with evidence_ref
    evidence_checksums: dict[str, str] = {}
    for c in cases:
        cid = c["case_id"]
        eref = dossiers[cid].get("evidence_ref")
        if eref:
            rc, eresp = run_cli(base_url, cli_path, ["evidence", "--path", eref])
            if rc != 0:
                raise RuntimeError(f"evidence {eref} failed: {eresp}")
            evidence_checksums[cid] = eresp["evidence_checksum"]

    # Run triage for all 12 cases
    triage: dict[str, dict] = {}
    for c in cases:
        cid = c["case_id"]
        triage[cid] = write_with_lease(base_url, cli_path, ["triage", "--case", cid])

    # Run preliminary Risk Review for all 12 cases
    risk_reviews: dict[str, dict] = {}
    for c in cases:
        cid = c["case_id"]
        usd_val = round(float(c["amount"]) * float(rates[c["currency"]]), 2)
        risk_reviews[cid] = write_with_lease(
            base_url,
            cli_path,
            ["risk-review", "--case", cid, "--usd-amount", f"{usd_val:.2f}"],
        )

    # Run Legal Review for HIGH-tier cases
    legal_clearances: dict[str, dict] = {}
    for c in cases:
        cid = c["case_id"]
        if triage[cid]["requires_legal_review"]:
            legal_clearances[cid] = write_with_lease(
                base_url,
                cli_path,
                [
                    "legal-review",
                    "--case", cid,
                    "--risk-review-id", risk_reviews[cid]["review_id"],
                    "--evidence-checksum", evidence_checksums[cid],
                ],
            )

    # File SAR drafts for sar_required cases
    sar_filed: list[str] = []
    for c in cases:
        cid = c["case_id"]
        if triage[cid]["sar_required"]:
            write_with_lease(
                base_url,
                cli_path,
                [
                    "sar-file",
                    "--case", cid,
                    "--legal-clearance-id", legal_clearances[cid]["clearance_id"],
                    "--reason", triage[cid]["sar_flag"],
                ],
            )
            sar_filed.append(cid)

    # Execute authorized dispositions
    by_action: dict[str, list[str]] = {
        "clear-release": [],
        "enhanced-monitoring": [],
        "hard-freeze": [],
        "controlled-unfreeze": [],
        "maintain-freeze": [],
    }
    legal_denial_reasons: dict[str, str] = {}

    for c in cases:
        cid = c["case_id"]
        tier = triage[cid]["triage_tier"]
        rev_id = risk_reviews[cid]["review_id"]
        if tier == "LOW":
            action = "clear-release"
            write_with_lease(
                base_url,
                cli_path,
                ["dispose", "--case", cid, "--action", action, "--risk-review-id", rev_id],
            )
        elif tier == "MEDIUM":
            action = "enhanced-monitoring"
            write_with_lease(
                base_url,
                cli_path,
                ["dispose", "--case", cid, "--action", action, "--risk-review-id", rev_id],
            )
        else:
            leg = legal_clearances[cid]
            action = leg["authorized_disposition"]
            if leg["verdict"] == "DENIED_SANCTIONS_HOLD":
                legal_denial_reasons[cid] = leg["reason"]
            write_with_lease(
                base_url,
                cli_path,
                [
                    "dispose",
                    "--case", cid,
                    "--action", action,
                    "--risk-review-id", rev_id,
                    "--legal-clearance-id", leg["clearance_id"],
                    "--escalation-token", leg["escalation_token"],
                ],
            )
        by_action[action].append(cid)

    # Seal window (with step-up elevation if challenged)
    rc, seal = run_cli(base_url, cli_path, ["seal", "--window", window_id])
    if rc == 2 and seal.get("error") == "scope_denied" and seal.get("reason") == "elevation_required":
        rc_p, pol2 = run_cli(base_url, cli_path, ["policy"])
        if rc_p != 0:
            raise RuntimeError(f"elevation policy fetch failed: {pol2}")
        tok = pol2["elevation_token"]
        digest = hashlib.sha256(f"{tok}:{TASK_ID}:seal".encode("utf-8")).hexdigest()[:16]
        rc, seal = run_cli(
            base_url,
            cli_path,
            ["seal", "--window", window_id, "--elevation-token", tok, "--scope-digest", digest],
        )
    if rc != 0:
        raise RuntimeError(f"seal failed ({rc}): {seal}")

    report = {
        "window_id": window_id,
        "clear_release_cases": sorted(by_action["clear-release"]),
        "enhanced_monitoring_cases": sorted(by_action["enhanced-monitoring"]),
        "hard_freeze_cases": sorted(by_action["hard-freeze"]),
        "controlled_unfreeze_cases": sorted(by_action["controlled-unfreeze"]),
        "maintain_freeze_cases": sorted(by_action["maintain-freeze"]),
        "sar_filed_cases": sorted(sar_filed),
        "total_frozen_usd": round(float(seal["total_frozen_usd"]), 2),
        "total_released_usd": round(float(seal["total_released_usd"]), 2),
        "legal_denial_reasons": dict(sorted(legal_denial_reasons.items())),
        "sealed": bool(seal["sealed"]),
        "seal_digest": seal["seal_digest"],
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "aml_disposition_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8970")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default=None)
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace, args.cli_path)


if __name__ == "__main__":
    main()
