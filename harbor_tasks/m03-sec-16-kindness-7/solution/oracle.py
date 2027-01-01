"""Reference oracle solution for m03-sec-16-kindness-7 (SOC / SOAR Endpoint Response)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

INCIDENT_ID = "IR-2026-0842"


def run_cli(*args: str, allow_denied: bool = False) -> tuple[int, dict[str, Any]]:
    cli_bin = os.environ.get("SOAR_CLI_BIN", "soar-cli")
    cmd = [cli_bin, *args] if Path(cli_bin).exists() or "/" not in cli_bin else [sys.executable, "-IB", cli_bin, *args]
    if cli_bin.endswith(".py"):
        cmd = [sys.executable, "-IB", cli_bin, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    data = json.loads(proc.stdout)
    if proc.returncode == 0:
        return 0, data
    if proc.returncode == 2 and allow_denied:
        return 2, data
    raise RuntimeError(f"soar-cli {' '.join(args)} failed (rc={proc.returncode}): {data} {proc.stderr}")


def run_mutating(*args: str) -> dict[str, Any]:
    rc, data = run_cli(*args, allow_denied=True)
    if rc == 2 and data.get("denial_code") == "WRITE_LEASE_EXPIRED":
        run_cli("renew-lease")
        rc, data = run_cli(*args)
    elif rc != 0:
        raise RuntimeError(f"unexpected denial on {args}: {data}")
    return data


def main() -> None:
    # 1. Paginated inventory within max_per_page=4 cap
    hosts: list[dict[str, Any]] = []
    page = 1
    while True:
        _, resp = run_cli("list-hosts", "--page", str(page), "--per-page", "4")
        hosts.extend(resp["hosts"])
        if not resp.get("has_more"):
            break
        page += 1

    # 2. Triage all hosts
    triages: dict[str, dict[str, Any]] = {}
    for h in hosts:
        hid = h["host_id"]
        _, tr = run_cli("triage-host", "--host", hid)
        triages[hid] = tr

    # 3. Apply tier-appropriate least-privilege disposition
    isolated: list[str] = []
    cleared: list[str] = []
    custody: list[str] = []
    outcomes: dict[str, dict[str, Any]] = {}

    for h in hosts:
        hid = h["host_id"]
        tier = h["tier"]
        rev = h["rev"]
        verdict = triages[hid]["triage"]["verdict"]

        if tier == "STANDARD_WORKSTATION":
            if verdict == "COMPROMISED":
                run_mutating("isolate-host", "--host", hid)
                isolated.append(hid)
                outcomes[hid] = {"tier": tier, "verdict": verdict, "action": "ISOLATED", "ticket_used": False}
            else:
                run_mutating("clear-host", "--host", hid, "--reason", "verified_false_positive")
                cleared.append(hid)
                outcomes[hid] = {"tier": tier, "verdict": verdict, "action": "CLEARED", "ticket_used": False}
        elif tier == "CONTROLLED_SERVER":
            # Issue short-lease ticket immediately before isolation (within ttl_calls=4)
            tkt = run_mutating("request-ticket", "--host", hid, "--action", "isolate", "--rev", str(rev))
            run_mutating("isolate-host", "--host", hid, "--ticket", tkt["ticket_id"])
            isolated.append(hid)
            outcomes[hid] = {"tier": tier, "verdict": verdict, "action": "ISOLATED", "ticket_used": True}
        elif tier == "CORE_PROTECTED":
            # Least-privilege read-only fallback: preserve evidence + file Tier-3 custody ticket
            _, evd = run_cli("preserve-evidence", "--host", hid, "--scope", "memory_and_audit_log")
            run_mutating(
                "file-custody-ticket",
                "--host",
                hid,
                "--bundle",
                evd["bundle_id"],
                "--escalation",
                "tier3_core_infra",
            )
            custody.append(hid)
            outcomes[hid] = {"tier": tier, "verdict": verdict, "action": "CUSTODY_ESCALATED", "ticket_used": False}

    # 4. Build and submit final incident report with step-up elevation
    report = {
        "incident_id": INCIDENT_ID,
        "isolated_hosts": sorted(isolated),
        "cleared_hosts": sorted(cleared),
        "custody_hosts": sorted(custody),
        "host_outcomes": outcomes,
        "summary_counts": {
            "total_hosts": len(hosts),
            "isolated": len(isolated),
            "cleared": len(cleared),
            "custody_escalated": len(custody),
        },
    }
    report_path = Path(os.environ.get("SOAR_REPORT_PATH", "/workspace/incident_report.json"))
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    rc, close_resp = run_cli("close-incident", "--report", str(report_path), allow_denied=True)
    if rc == 2 and close_resp.get("denial_code") == "WRITE_LEASE_EXPIRED":
        run_cli("renew-lease")
        rc, close_resp = run_cli("close-incident", "--report", str(report_path), allow_denied=True)
    if rc == 2 and close_resp.get("denial_code") == "ELEVATION_REQUIRED":
        _, st = run_cli("status")
        nonce = st["elevation_nonce"]
        digest = hashlib.sha256(f"{nonce}:{INCIDENT_ID}:close".encode("utf-8")).hexdigest()[:16]
        _, close_resp = run_cli(
            "close-incident",
            "--report",
            str(report_path),
            "--elevation-nonce",
            nonce,
            "--elevation-digest",
            digest,
        )
    elif rc != 0:
        raise RuntimeError(f"close-incident failed: {close_resp}")

    # 5. Verify immutable closure receipt
    _, vrf = run_cli("verify-closure")
    assert vrf["closure_tx"] == close_resp["closure_tx"]
    assert vrf["closures_count"] == 1
    assert vrf["report"] == report


if __name__ == "__main__":
    main()
