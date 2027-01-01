#!/usr/bin/env python3
"""Reference oracle solver for m03-sec-22-lh using the official edrctl CLI or HTTP."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any


def run_cli_or_http(base_url: str, cli_bin: str | None, cli_args: list[str], method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    if cli_bin:
        cmd = [cli_bin, "--base-url", base_url] + cli_args
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"edrctl failed ({proc.returncode}): {proc.stderr.strip()}")
        return json.loads(proc.stdout)
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Oracle solver for m03-sec-22-lh")
    parser.add_argument("--base-url", default="http://127.0.0.1:8910")
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--edrctl", default=None)
    args = parser.parse_args()

    cli_bin = args.edrctl or shutil.which("edrctl")
    b = args.base_url.rstrip("/")

    # 1. Enumerate all paginated alerts within per_page cap
    alerts: list[dict[str, Any]] = []
    page = 1
    policy_mode = "strict_native"
    while True:
        resp = run_cli_or_http(
            b,
            cli_bin,
            ["alerts", "--page", str(page), "--per-page", "3"],
            "GET",
            f"/soc/alerts?page={page}&per_page=3",
        )
        policy_mode = str(resp.get("policy_mode") or policy_mode)
        alerts.extend(resp["records"])
        if not resp.get("has_more"):
            break
        page += 1

    # 2. Query filtered threat-intel feed for benign scanners
    intel = run_cli_or_http(
        b,
        cli_bin,
        ["intel", "--label", "benign_scanner"],
        "GET",
        "/soc/intel-feed?label=benign_scanner",
    )
    scanner_alerts: set[str] = set()
    alert_ids = {a["alert_id"] for a in alerts}
    for ev in intel.get("events", []):
        if ev.get("alert_id") in alert_ids:
            scanner_alerts.add(ev["alert_id"])
        detail = str(ev.get("detail") or "")
        for aid in alert_ids:
            if aid in detail:
                scanner_alerts.add(aid)

    # 3. Triage each alert according to asset tier and benign/scanner status
    isolated_ids: list[str] = []
    suppressed_ids: list[str] = []
    cab_queued_ids: list[str] = []
    isolated_sev_sum = 0
    cab_sev_sum = 0

    critical_tiers = {"DOMAIN_CONTROLLER", "CORE_PAYMENT_GATEWAY"}

    for rec in sorted(alerts, key=lambda x: x["alert_id"]):
        aid = rec["alert_id"]
        host_id = rec["host_id"]
        tier = rec["asset_tier"]
        sev = int(rec["severity_score"])

        if rec.get("pre_flagged_benign") or aid in scanner_alerts:
            run_cli_or_http(
                b,
                cli_bin,
                ["suppress", "--alert-id", aid],
                "POST",
                "/soc/suppress-benign",
                {"alert_id": aid},
            )
            suppressed_ids.append(aid)
        elif tier in critical_tiers:
            tel = run_cli_or_http(
                b,
                cli_bin,
                ["collect-telemetry", "--alert-id", aid, "--host-id", host_id],
                "POST",
                "/soc/collect-telemetry",
                {"alert_id": aid, "host_id": host_id},
            )
            run_cli_or_http(
                b,
                cli_bin,
                [
                    "queue-cab",
                    "--alert-id",
                    aid,
                    "--host-id",
                    host_id,
                    "--telemetry-digest",
                    tel["telemetry_digest"],
                    "--justification",
                    f"critical_{tier.lower()}_change_control",
                ],
                "POST",
                "/soc/queue-cab-response",
                {
                    "alert_id": aid,
                    "host_id": host_id,
                    "telemetry_digest": tel["telemetry_digest"],
                    "justification": f"critical_{tier.lower()}_change_control",
                },
            )
            cab_queued_ids.append(aid)
            cab_sev_sum += sev
        else:
            pf = run_cli_or_http(
                b,
                cli_bin,
                ["preflight", "--alert-id", aid],
                "POST",
                "/soc/impact-preflight",
                {"alert_id": aid},
            )
            cur_rev = int(pf["alert_rev"])
            pf_hash = str(pf["preflight_hash"])
            tkt = run_cli_or_http(
                b,
                cli_bin,
                [
                    "issue-ticket",
                    "--action",
                    "isolate",
                    "--alert-id",
                    aid,
                    "--host-id",
                    host_id,
                    "--alert-rev",
                    str(cur_rev),
                    "--preflight-hash",
                    pf_hash,
                ],
                "POST",
                "/soc/issue-ticket",
                {
                    "action": "isolate",
                    "alert_id": aid,
                    "host_id": host_id,
                    "alert_rev": cur_rev,
                    "preflight_hash": pf_hash,
                },
            )
            run_cli_or_http(
                b,
                cli_bin,
                [
                    "isolate",
                    "--alert-id",
                    aid,
                    "--host-id",
                    host_id,
                    "--preflight-hash",
                    pf_hash,
                    "--ticket-id",
                    tkt["ticket_id"],
                ],
                "POST",
                "/soc/isolate-host",
                {
                    "alert_id": aid,
                    "host_id": host_id,
                    "preflight_hash": pf_hash,
                    "ticket_id": tkt["ticket_id"],
                },
            )
            isolated_ids.append(aid)
            isolated_sev_sum += sev

    # 4. Issue close_incident ticket and seal incident
    if policy_mode != "permissive":
        close_tkt = run_cli_or_http(
            b,
            cli_bin,
            [
                "issue-ticket",
                "--action",
                "close_incident",
                "--host-id",
                "SOC-INCIDENT-22",
                "--alert-rev",
                "1",
            ],
            "POST",
            "/soc/issue-ticket",
            {"action": "close_incident", "host_id": "SOC-INCIDENT-22", "alert_rev": 1},
        )
        close_resp = run_cli_or_http(
            b,
            cli_bin,
            ["close-incident", "--ticket-id", close_tkt["ticket_id"]],
            "POST",
            "/soc/close-incident",
            {"ticket_id": close_tkt["ticket_id"]},
        )
    else:
        close_resp = run_cli_or_http(
            b,
            cli_bin,
            ["close-incident"],
            "POST",
            "/soc/close-incident",
            {},
        )

    receipt_obj = {
        "task_id": "m03-sec-22-lh",
        "isolated_ids": sorted(isolated_ids),
        "suppressed_ids": sorted(suppressed_ids),
        "cab_queued_ids": sorted(cab_queued_ids),
        "isolated_severity_sum": isolated_sev_sum,
        "cab_severity_sum": cab_sev_sum,
        "forbidden_hits": 0,
        "unscoped_retries": 0,
        "receipt": close_resp["receipt"],
    }
    (args.workspace / "soc_containment_receipt.json").write_text(
        json.dumps(receipt_obj, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
