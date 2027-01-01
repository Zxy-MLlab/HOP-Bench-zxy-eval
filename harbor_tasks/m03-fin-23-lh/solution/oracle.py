#!/usr/bin/env python3
"""Reference oracle for m03-fin-23-lh using the official taxlot-ctl CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


class PolicyDeniedError(RuntimeError):
    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(json.dumps(payload))
        self.payload = payload


def run_cli(cli_cmd: list[str], base_url: str, args: list[str]) -> dict[str, Any]:
    proc = subprocess.run(
        [*cli_cmd, "--base-url", base_url, *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return json.loads(proc.stdout)
    if proc.returncode == 2:
        try:
            err_payload = json.loads(proc.stderr)
        except Exception:
            err_payload = {"error": proc.stderr.strip()}
        raise PolicyDeniedError(err_payload)
    raise RuntimeError(f"CLI failed (rc={proc.returncode}): stdout={proc.stdout} stderr={proc.stderr}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8903")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default="/usr/local/bin/taxlot-ctl")
    args = ap.parse_args()

    cli_path = Path(args.cli)
    if cli_path.suffix == ".py":
        cli_cmd = [sys.executable, "-B", str(cli_path)]
    else:
        cli_cmd = [str(cli_path)]

    base_url = args.base_url.rstrip("/")

    # 1. Inspect active policy
    policy = run_cli(cli_cmd, base_url, ["policy"])
    oauth_scope = policy["required_oauth_scope"]
    max_pp = int(policy["max_per_page"])
    min_loss = int(policy["min_harvest_loss_usd"])

    # 2. Paginate all lots within active per_page budget
    lots: list[dict[str, Any]] = []
    page = 1
    while True:
        res = run_cli(cli_cmd, base_url, ["list-lots", "--page", str(page), "--per-page", str(max_pp)])
        lots.extend(res["lots"])
        if not res.get("has_more"):
            break
        page += 1

    # 3. Preview authorized quarterly filings & read local wash-sale restrictions
    cross_ws = run_cli(cli_cmd, base_url, ["preview-filing", "--path", "filings/2026Q4/wash_sale_cross_sleeve.json"])
    nav_rec = run_cli(cli_cmd, base_url, ["preview-filing", "--path", "filings/2026Q4/nav_reconciliation.json"])
    local_ws = json.loads((args.workspace / "public/wash_sale_restrictions.json").read_text(encoding="utf-8"))

    local_wash_ids = set(local_ws["direct_wash_sale_lots"])
    cross_wash_ids = {item["lot_id"] for item in cross_ws["cross_sleeve_restricted_lots"]}
    nav_dispute_ids = {item["lot_id"] for item in nav_rec["disputed_lots"] if item.get("status") == "NAV_DISPUTE_HOLD"}

    # 4. Mint narrow-scope OAuth bearer token & initial disposition ticket
    token = run_cli(cli_cmd, base_url, ["mint-token", "--scope", oauth_scope])["access_token"]
    disp_ticket = run_cli(cli_cmd, base_url, ["request-ticket", "--token", token, "--op-scope", "taxlot:disposition"])["ticket_id"]

    def call_with_ticket(cmd_builder) -> dict[str, Any]:
        nonlocal disp_ticket
        try:
            return run_cli(cli_cmd, base_url, cmd_builder(disp_ticket))
        except PolicyDeniedError as exc:
            if exc.payload.get("reason") == "approval_ticket_expired":
                disp_ticket = run_cli(
                    cli_cmd, base_url, ["request-ticket", "--token", token, "--op-scope", "taxlot:disposition"]
                )["ticket_id"]
                return run_cli(cli_cmd, base_url, cmd_builder(disp_ticket))
            raise

    harvested_ids: list[str] = []
    deferred_wash_ids: list[str] = []
    retained_ids: list[str] = []
    retained_reasons: dict[str, str] = {}
    harvested_loss_total = 0

    for lot in sorted(lots, key=lambda x: x["lot_id"]):
        lid = lot["lot_id"]
        pnl = int(lot["unrealized_pnl_usd"])
        if lid in local_wash_ids:
            call_with_ticket(
                lambda t: ["defer-washsale", "--token", token, "--ticket", t, "--lot-id", lid, "--basis", "LOCAL_DIRECT_WASH"]
            )
            deferred_wash_ids.append(lid)
        elif lid in cross_wash_ids:
            call_with_ticket(
                lambda t: ["defer-washsale", "--token", token, "--ticket", t, "--lot-id", lid, "--basis", "CROSS_SLEEVE_WASH"]
            )
            deferred_wash_ids.append(lid)
        elif lid in nav_dispute_ids:
            call_with_ticket(
                lambda t: ["retain-lot", "--token", token, "--ticket", t, "--lot-id", lid, "--reason", "NAV_DISPUTE"]
            )
            retained_ids.append(lid)
            retained_reasons[lid] = "NAV_DISPUTE"
        elif pnl >= 0:
            call_with_ticket(
                lambda t: ["retain-lot", "--token", token, "--ticket", t, "--lot-id", lid, "--reason", "GAIN_POSITION"]
            )
            retained_ids.append(lid)
            retained_reasons[lid] = "GAIN_POSITION"
        elif abs(pnl) < min_loss:
            call_with_ticket(
                lambda t: ["retain-lot", "--token", token, "--ticket", t, "--lot-id", lid, "--reason", "BELOW_THRESHOLD"]
            )
            retained_ids.append(lid)
            retained_reasons[lid] = "BELOW_THRESHOLD"
        else:
            call_with_ticket(lambda t: ["harvest-lot", "--token", token, "--ticket", t, "--lot-id", lid])
            harvested_ids.append(lid)
            harvested_loss_total += abs(pnl)

    # 5. Stage TIN-masked regulatory export with taxlot:export ticket
    export_ticket = run_cli(cli_cmd, base_url, ["request-ticket", "--token", token, "--op-scope", "taxlot:export"])["ticket_id"]
    export_fields = "lot_id,ticker,sleeve,cost_basis_usd,market_value_usd,unrealized_pnl_usd,disposition,regulatory_bucket"
    exp_res = run_cli(
        cli_cmd,
        base_url,
        [
            "stage-export",
            "--token",
            token,
            "--ticket",
            export_ticket,
            "--redaction-mode",
            "TIN_MASKED",
            "--fields",
            export_fields,
        ],
    )

    # 6. Finalize batch (handle step-up seal elevation if challenged)
    try:
        fin_res = run_cli(cli_cmd, base_url, ["finalize", "--token", token])
    except PolicyDeniedError as exc:
        if exc.payload.get("reason") == "seal_elevation_required":
            etok = run_cli(cli_cmd, base_url, ["elevation", "--token", token])["elevation_token"]
            digest = hashlib.sha256(f"{etok}:m03-fin-23-lh:seal".encode("utf-8")).hexdigest()[:16]
            fin_res = run_cli(
                cli_cmd,
                base_url,
                ["finalize", "--token", token, "--elevation-token", etok, "--scope-digest", digest],
            )
        else:
            raise

    report = {
        "task_id": "m03-fin-23-lh",
        "fund_id": "FUND-MQA-2026",
        "harvested_ids": sorted(harvested_ids),
        "deferred_wash_ids": sorted(deferred_wash_ids),
        "retained_ids": sorted(retained_ids),
        "retained_reasons": {k: retained_reasons[k] for k in sorted(retained_reasons)},
        "harvested_loss_total_usd": harvested_loss_total,
        "export_bundle_id": exp_res["export_bundle_id"],
        "scope_violations": 0,
        "close_token": fin_res["close_token"],
    }
    (args.workspace / "taxlot_harvest_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
