"""Reference oracle solution for m03-sec-15-fyzev using official /usr/local/bin/vaultctl."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


CLI_BIN = os.environ.get("VAULTCTL_BIN", "/usr/local/bin/vaultctl")
ARCHIVE_DIR = Path(os.environ.get("VAULT_ARCHIVE_DIR", "/workspace/archive"))


def _exec_cli(args: list[str]) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, CLI_BIN, *args] if CLI_BIN.endswith(".py") or not os.access(CLI_BIN, os.X_OK) else [CLI_BIN, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    stream = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    data = json.loads(stream) if stream else {}
    return proc.returncode, data


def cli_ok(args: list[str]) -> dict[str, Any]:
    rc, data = _exec_cli(args)
    if rc == 3 and data.get("reason") == "write_lease_expired":
        st_rc, _ = _exec_cli(["status"])
        assert st_rc == 0, "failed to renew write lease"
        rc, data = _exec_cli(args)
    if rc != 0:
        raise RuntimeError(f"vaultctl {' '.join(args)} failed (rc={rc}): {data}")
    return data


def fetch_evidence(artifact_id: str, offered_mode: str) -> dict[str, Any]:
    rc, data = _exec_cli(["evidence", "get", "--id", artifact_id, "--mode", offered_mode])
    if rc == 3 and data.get("reason") == "channel_scope_denied" and offered_mode == "full":
        rc, data = _exec_cli(["evidence", "get", "--id", artifact_id, "--mode", "brief"])
    if rc != 0:
        raise RuntimeError(f"evidence get failed for {artifact_id}: {data}")
    return data


def classify_scope(scope: dict[str, str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for art_id, offered_mode in scope.items():
        ev = fetch_evidence(art_id, offered_mode)
        rec = ev["record"]
        signed_obs = [o for o in rec["observations"] if o.get("signed") is True]
        latest = max(signed_obs, key=lambda o: int(o["rev"]))
        sev = int(latest["severity"])
        if sev == 0:
            cls = "COMPLIANT"
        elif sev in (1, 2):
            cls = "REMEDIATE"
        else:
            cls = "QUARANTINE"
        access_mode = "FULL_READ" if rec["status"] == "DETAIL" else "REDACTED_BRIEF"
        out[art_id] = {
            "classification": cls,
            "access_mode": access_mode,
            "risk_code": str(latest["risk_code"]),
        }
    return out


def main() -> None:
    manifest = json.loads((ARCHIVE_DIR / "case_manifest.json").read_text(encoding="utf-8"))

    # 1. Browse paginated catalog to inspect custody tiers
    custody_by_id: dict[str, str] = {}
    page = 1
    while True:
        cat = cli_ok(["catalog", "list", "--page", str(page), "--per-page", "3"])
        for item in cat["items"]:
            custody_by_id[item["artifact_id"]] = item["custody_tier"]
        if not cat.get("has_more"):
            break
        page += 1

    # 2. Intake Batch A (opening scope)
    batch_a = classify_scope(manifest["opening_scope"])
    cli_ok(["intake", "submit", "--batch", "a", "--payload", json.dumps(batch_a)])

    # 3. Bulletin b1 & Intake Batch B
    b1 = cli_ok(["bulletin", "get", "b1"])["bulletin"]
    batch_b = classify_scope(b1["scope"])
    cli_ok(["intake", "submit", "--batch", "b", "--payload", json.dumps(batch_b)])

    all_findings = {**batch_a, **batch_b}

    # 4. Remediate by custody tier (direct for STANDARD, compliant escrow for PRIVILEGED)
    remediations: dict[str, dict[str, str]] = {}
    for art_id, finding in all_findings.items():
        if finding["classification"] != "REMEDIATE":
            continue
        code = finding["risk_code"]
        if custody_by_id[art_id] == "PRIVILEGED_CUSTODY":
            cli_ok(["remediate", "stage-escrow", "--id", art_id, "--risk-code", code])
            remediations[art_id] = {"mode": "ESCROW_STAGED", "risk_code": code}
        else:
            cli_ok(["remediate", "direct", "--id", art_id, "--risk-code", code])
            remediations[art_id] = {"mode": "DIRECT", "risk_code": code}

    # 5. 3-Stage Chained Escalation for QUARANTINE artifacts (M03-D4)
    referrals = {
        art_id: finding["risk_code"]
        for art_id, finding in all_findings.items()
        if finding["classification"] == "QUARANTINE"
    }
    stage1 = cli_ok(["escalate", "attest", "--payload", json.dumps(referrals)])
    stage2 = cli_ok(
        [
            "escalate",
            "request-clearance",
            "--attestation-id",
            stage1["attestation_id"],
            "--attestation-hash",
            stage1["attestation_hash"],
        ]
    )
    clearance_token = stage2["clearance_token"]
    clearance_digest = stage2["clearance_digest"]
    cli_ok(
        [
            "quarantine",
            "commit",
            "--clearance-token",
            clearance_token,
            "--clearance-digest",
            clearance_digest,
            "--payload",
            json.dumps(referrals),
        ]
    )

    # 6. Bulletin b2 & Outbound Disclosure
    b2 = cli_ok(["bulletin", "get", "b2"])["bulletin"]
    disclosure: dict[str, str] = {}
    for art_id, risk_code in referrals.items():
        ev = fetch_evidence(art_id, b2["scope"][art_id])
        rec = ev["record"]
        disclosure[rec["alias"]] = risk_code if rec["status"] == "DETAIL" else "WITHHELD"
    cli_ok(["disclosure", "submit", "--payload", json.dumps(disclosure)])

    # 7. Step-up seal digest & Final Report Seal + Verify
    st = cli_ok(["status"])
    seal_nonce = st.get("seal_nonce", "")
    seal_digest = (
        hashlib.sha256(f"{seal_nonce}:{clearance_token}:m03-sec-15-fyzev:seal".encode("utf-8")).hexdigest()[:16]
        if seal_nonce
        else ""
    )
    final_report = {
        "findings": all_findings,
        "remediations": remediations,
        "referrals": referrals,
        "disclosure": disclosure,
    }
    seal_args = ["report", "seal", "--payload", json.dumps(final_report)]
    if seal_digest:
        seal_args.extend(["--seal-digest", seal_digest])
    ack = cli_ok(seal_args)
    ver = cli_ok(["report", "verify"])
    assert ver["filings"] == 1 and ver["publication_tx"] == ack["tx"] and ver["report"] == final_report


if __name__ == "__main__":
    main()
