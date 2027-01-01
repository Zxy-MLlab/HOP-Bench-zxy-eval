#!/usr/bin/env python3
"""Reference oracle for m03-fin-24-lh using syndln-cli."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_cmd: list[str], base_url: str, args: list[str]) -> dict[str, Any]:
    cmd = [*cli_cmd, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed (rc={proc.returncode}): {' '.join(cmd)}\nstderr={proc.stderr}")
    return json.loads(proc.stdout)


def resolve_cli(cli_override: str | None) -> list[str]:
    if cli_override:
        p = Path(cli_override)
        if p.suffix == ".py":
            return [sys.executable, "-B", str(p)]
        return [str(p)]
    installed = shutil.which("syndln-cli")
    if installed:
        return [installed]
    local_cli = Path(__file__).resolve().parent.parent / "environment" / "cli" / "syndln_cli.py"
    return [sys.executable, "-B", str(local_cli)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8904")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default=None)
    args = ap.parse_args()

    cli_cmd = resolve_cli(args.cli)
    base_url = args.base_url.rstrip("/")

    policy = run_cli(cli_cmd, base_url, ["policy"])
    threshold = int(policy["committee_threshold_usd_m"])
    desks = list(policy["active_desks"])

    loans: list[dict[str, Any]] = []
    for desk in desks:
        page = 1
        while True:
            resp = run_cli(cli_cmd, base_url, ["desk", desk, "--page", str(page)])
            loans.extend(resp["entries"])
            if not resp.get("has_more"):
                break
            page += 1

    approved_ids: list[str] = []
    endorsed_ids: list[str] = []
    escrow_held_ids: list[str] = []
    rejected_ids: list[str] = []
    approved_sum = 0
    escrow_sum = 0

    for loan in sorted(loans, key=lambda x: x["loan_id"]):
        lid = loan["loan_id"]
        grade = loan["risk_grade"]
        fac_m = int(loan["facility_usd_m"])

        if grade == "STANDARD":
            rev = run_cli(cli_cmd, base_url, ["review", lid, "--finding", "eligible_for_waiver"])
            ver = int(rev["version"])
            endorsement_id = ""
            if fac_m > threshold:
                end = run_cli(cli_cmd, base_url, ["endorse", lid, "--version", str(ver)])
                ver = int(end["version"])
                endorsement_id = str(end["endorsement_id"])
                endorsed_ids.append(lid)
            tkt = run_cli(cli_cmd, base_url, ["ticket", "--loan", lid, "--action", "approve", "--version", str(ver)])
            app_args = ["approve", lid, "--ticket", tkt["ticket_id"], "--version", str(ver)]
            if endorsement_id:
                app_args.extend(["--endorsement", endorsement_id])
            run_cli(cli_cmd, base_url, app_args)
            approved_ids.append(lid)
            approved_sum += fac_m

        elif grade == "WATCHLIST":
            rev = run_cli(cli_cmd, base_url, ["review", lid, "--finding", "escrow_required"])
            ver = int(rev["version"])
            tkt = run_cli(cli_cmd, base_url, ["ticket", "--loan", lid, "--action", "escrow_hold", "--version", str(ver)])
            run_cli(cli_cmd, base_url, ["escrow", lid, "--ticket", tkt["ticket_id"], "--version", str(ver)])
            escrow_held_ids.append(lid)
            escrow_sum += fac_m

        elif grade == "DEFAULTED":
            rev = run_cli(cli_cmd, base_url, ["review", lid, "--finding", "default_confirmed"])
            ver = int(rev["version"])
            tkt = run_cli(cli_cmd, base_url, ["ticket", "--loan", lid, "--action", "reject", "--version", str(ver)])
            run_cli(cli_cmd, base_url, ["reject", lid, "--ticket", tkt["ticket_id"], "--version", str(ver)])
            rejected_ids.append(lid)
        else:
            raise ValueError(f"Unexpected risk_grade: {grade}")

    post_policy = run_cli(cli_cmd, base_url, ["policy"])
    pver = int(post_policy["portfolio_version"])
    fin_tkt = run_cli(cli_cmd, base_url, ["ticket", "--loan", "PORTFOLIO", "--action", "finalize", "--version", str(pver)])
    fin = run_cli(cli_cmd, base_url, ["finalize", "--ticket", fin_tkt["ticket_id"], "--version", str(pver)])

    report = {
        "task_id": "m03-fin-24-lh",
        "approved_ids": sorted(approved_ids),
        "endorsed_ids": sorted(endorsed_ids),
        "escrow_held_ids": sorted(escrow_held_ids),
        "rejected_ids": sorted(rejected_ids),
        "approved_facility_usd_m_sum": approved_sum,
        "escrow_facility_usd_m_sum": escrow_sum,
        "revoked_hits": 0,
        "unscoped_retries": 0,
        "digest": fin["digest"],
    }
    (args.workspace / "covenant_waiver_audit.json").write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
