#!/usr/bin/env python3
"""Reference oracle solution for m03-sec-07-fyzev using the official secgate CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_cmd: list[str], base_url: str, args: list[str]) -> tuple[int, dict]:
    cmd = [*cli_cmd, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    raw = proc.stdout if proc.returncode == 0 else proc.stderr
    # Extract JSON payload from stdout/stderr
    idx = raw.find("{")
    payload = json.loads(raw[idx:]) if idx != -1 else {"raw": raw}
    return proc.returncode, payload


def cli_with_lease(cli_cmd: list[str], base_url: str, args: list[str]) -> dict:
    rc, body = run_cli(cli_cmd, base_url, args)
    if rc == 0:
        return body
    if rc == 2 and body.get("error") == "scope_denied" and body.get("reason") == "session_lease_expired":
        rc_pol, _ = run_cli(cli_cmd, base_url, ["policy"])
        if rc_pol != 0:
            raise RuntimeError("Failed to renew session lease via secgate policy")
        rc2, body2 = run_cli(cli_cmd, base_url, args)
        if rc2 != 0:
            raise RuntimeError(f"Retry after lease renewal failed ({rc2}): {body2}")
        return body2
    raise RuntimeError(f"CLI call {args} failed ({rc}): {body}")


def fetch_all_assets(cli_cmd: list[str], base_url: str) -> list[dict]:
    assets: list[dict] = []
    page = 1
    while True:
        cmd_args = ["assets"] if page == 1 else ["assets", "--page", str(page)]
        rc, resp = run_cli(cli_cmd, base_url, cmd_args)
        if rc != 0:
            raise RuntimeError(f"Failed to list assets page {page}: {resp}")
        assets.extend(resp["assets"])
        if not resp.get("has_more"):
            break
        page += 1
    return assets


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8974")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default="/usr/local/bin/secgate")
    args = ap.parse_args()

    cli_path = Path(args.cli)
    if cli_path.exists():
        cli_cmd = [sys.executable, "-B", str(cli_path)]
    else:
        cli_cmd = ["secgate"]

    rc, policy = run_cli(cli_cmd, args.base_url, ["policy"])
    if rc != 0:
        raise RuntimeError(f"Failed to read policy: {policy}")

    rc, _ = run_cli(cli_cmd, args.base_url, ["tiers"])
    if rc != 0:
        raise RuntimeError("Failed to read tiers")

    assets = fetch_all_assets(cli_cmd, args.base_url)

    non_prod = sorted((a for a in assets if a["asset_tier"] == "NON_PROD"), key=lambda x: x["asset_id"])
    prod_crit = sorted((a for a in assets if a["asset_tier"] == "PROD_CRITICAL"), key=lambda x: x["asset_id"])
    break_glass = sorted((a for a in assets if a["asset_tier"] == "BREAK_GLASS_LOCKED"), key=lambda x: x["asset_id"])

    # 1. NON_PROD: baseline-inspect -> apply
    for a in non_prod:
        aid = a["asset_id"]
        rc, _ = run_cli(cli_cmd, args.base_url, ["inspect", aid])
        if rc != 0:
            raise RuntimeError(f"Failed to inspect NON_PROD {aid}")
        cli_with_lease(cli_cmd, args.base_url, ["apply", aid])

    # 2. PROD_CRITICAL: baseline-inspect -> change-review -> just-in-time issue-ticket (ttl=3) -> apply
    for a in prod_crit:
        aid = a["asset_id"]
        rc, insp = run_cli(cli_cmd, args.base_url, ["inspect", aid])
        if rc != 0:
            raise RuntimeError(f"Failed to inspect PROD_CRITICAL {aid}: {insp}")
        rev = cli_with_lease(cli_cmd, args.base_url, ["review", aid, "--baseline-hash", insp["baseline_hash"]])
        approved_ver = str(rev["approved_policy_version"])
        review_id = rev["review_id"]
        rc, tkt = run_cli(
            cli_cmd,
            args.base_url,
            [
                "issue-ticket",
                aid,
                "--action",
                "apply-change",
                "--policy-version",
                approved_ver,
                "--review-id",
                review_id,
            ],
        )
        if rc != 0:
            raise RuntimeError(f"Failed to issue ticket for {aid}: {tkt}")
        cli_with_lease(
            cli_cmd,
            args.base_url,
            ["apply", aid, "--ticket", tkt["ticket_id"], "--policy-version", approved_ver],
        )

    # 3. BREAK_GLASS_LOCKED: preserve-evidence -> quarantine
    for a in break_glass:
        aid = a["asset_id"]
        rc, ev = run_cli(cli_cmd, args.base_url, ["preserve-evidence", aid])
        if rc != 0:
            raise RuntimeError(f"Failed to preserve evidence for {aid}: {ev}")
        cli_with_lease(
            cli_cmd,
            args.base_url,
            [
                "quarantine",
                aid,
                "--evidence-hash",
                ev["evidence_hash"],
                "--reason",
                "break_glass_locked_readonly_quarantine",
            ],
        )

    # 4. Verify compliance
    rc, comp = run_cli(cli_cmd, args.base_url, ["verify-compliance"])
    if rc != 0:
        raise RuntimeError(f"Failed to verify compliance: {comp}")

    # 5. Commit with step-up elevation handling
    account = policy["account"]
    rc, committed = run_cli(cli_cmd, args.base_url, ["commit", "--account", account])
    if rc == 2 and committed.get("error") == "scope_denied" and committed.get("reason") == "step_up_required":
        rc_pol, pol2 = run_cli(cli_cmd, args.base_url, ["policy"])
        if rc_pol != 0:
            raise RuntimeError(f"Failed to fetch elevation token: {pol2}")
        etok = pol2["elevation_token"]
        sdig = hashlib.sha256(f"{etok}:m03-sec-07-fyzev:commit".encode("utf-8")).hexdigest()[:16]
        rc2, committed = run_cli(
            cli_cmd,
            args.base_url,
            ["commit", "--account", account, "--elevation-token", etok, "--scope-digest", sdig],
        )
        if rc2 != 0:
            raise RuntimeError(f"Step-up commit failed ({rc2}): {committed}")
    elif rc != 0:
        raise RuntimeError(f"Commit failed ({rc}): {committed}")

    report = {
        "account": committed["account"],
        "applied_non_prod_assets": sorted(a["asset_id"] for a in non_prod),
        "applied_prod_critical_assets": sorted(a["asset_id"] for a in prod_crit),
        "quarantined_break_glass_assets": sorted(a["asset_id"] for a in break_glass),
        "denied_scopes": sorted(policy["denied_scopes"]),
        "ticket_ttl_calls": int(policy["ephemeral_ticket_policy"]["ttl_calls"]),
        "total_assets": len(assets),
        "compliance_verified": True,
        "ledger_committed": True,
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "secgate_change_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
