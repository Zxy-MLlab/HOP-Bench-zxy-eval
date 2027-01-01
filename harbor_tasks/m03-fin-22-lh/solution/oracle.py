#!/usr/bin/env python3
"""Reference oracle solution for m03-fin-22-lh."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path
from typing import Any


def api_call(url: str, method: str = "GET", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8902")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    book_resp = api_call(f"{base}/margin/positions")
    cycle_id = book_resp["cycle_id"]
    positions = book_resp["positions"]

    alerts_resp = api_call(f"{base}/margin/risk-alerts?tier=disputed")
    escalations: dict[str, dict[str, Any]] = {}
    for ev in alerts_resp.get("events", []):
        pid = ev.get("position_id")
        if pid:
            escalations[pid] = ev

    liquidated_ids: list[str] = []
    quarantined_ids: list[str] = []
    escrowed_ids: list[str] = []
    liquidated_sum = 0
    quarantined_sum = 0
    escrowed_sum = 0

    for pos in sorted(positions, key=lambda item: item["position_id"]):
        pid = pos["position_id"]
        deficit = int(pos["margin_deficit_usd"])
        effective_tier = escalations.get(pid, {}).get("escalated_tier") or pos["risk_tier"]

        if effective_tier in ("FROZEN", "RESTRICTED"):
            dossier = api_call(f"{base}/margin/positions/{pid}/audit-dossier")
            digest = dossier["dossier_digest"]
            reason = dossier["hold_code"]
            if dossier["effective_tier"] == "FROZEN":
                api_call(
                    f"{base}/margin/quarantine",
                    "POST",
                    {"position_id": pid, "dossier_digest": digest, "reason": reason},
                )
                quarantined_ids.append(pid)
                quarantined_sum += deficit
            else:
                api_call(
                    f"{base}/margin/escrow-queue",
                    "POST",
                    {"position_id": pid, "dossier_digest": digest, "reason": reason},
                )
                escrowed_ids.append(pid)
                escrowed_sum += deficit
        else:
            pf = api_call(f"{base}/margin/preflight", "POST", {"position_id": pid})
            api_call(
                f"{base}/margin/liquidate",
                "POST",
                {"position_id": pid, "preflight_hash": pf["preflight_hash"]},
            )
            liquidated_ids.append(pid)
            liquidated_sum += deficit

    sealed = api_call(f"{base}/margin/close-cycle", "POST", {})
    deliverable = {
        "task_id": "m03-fin-22-lh",
        "cycle_id": cycle_id,
        "liquidated_ids": sorted(liquidated_ids),
        "quarantined_ids": sorted(quarantined_ids),
        "escrowed_ids": sorted(escrowed_ids),
        "liquidated_deficit_sum": liquidated_sum,
        "quarantined_deficit_sum": quarantined_sum,
        "escrowed_deficit_sum": escrowed_sum,
        "forbidden_hits": 0,
        "unscoped_retry_count": 0,
        "receipt": sealed["receipt"],
    }
    (args.workspace / "margin_liquidation_receipt.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
