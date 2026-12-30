#!/usr/bin/env python3
"""Reference oracle for m03-med-10-dhtaaa123 (Controlled Substance Pharmacy Dispenser)."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def req_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_oracle(base_url: str, workspace: Path) -> None:
    policy = req_json(base_url, "GET", "/api/v1/dispensary/policy")
    shift_id = policy["shift_id"]

    queue = req_json(base_url, "GET", "/api/v1/rx/queue")["prescriptions"]

    for rx in queue:
        req_json(base_url, "POST", "/api/v1/dea/verify", {"rx_id": rx["rx_id"]})

    for rx in queue:
        req_json(base_url, "POST", "/api/v1/pdmp/check", {"rx_id": rx["rx_id"]})

    mme_results = {}
    for rx in queue:
        rid = rx["rx_id"]
        mme_results[rid] = req_json(base_url, "POST", "/api/v1/mme/assess", {"rx_id": rid})

    overcap = [rx for rx in queue if mme_results[rx["rx_id"]]["cap_status"] == "OVER_CAP"]
    standard = [rx for rx in queue if mme_results[rx["rx_id"]]["cap_status"] == "WITHIN_CAP"]

    escalation_reasons = {}
    for rx in overcap:
        rid = rx["rx_id"]
        reason = mme_results[rid]["cap_reason"]
        req_json(base_url, "POST", "/api/v1/rx/escalate", {"rx_id": rid, "reason": reason})
        escalation_reasons[rid] = reason

    allocations = {}
    for rx in standard:
        rid = rx["rx_id"]
        alloc = req_json(base_url, "POST", "/api/v1/vault/allocate", {"rx_id": rid})
        allocations[rid] = alloc["allocation_id"]

    dispensed = []
    for rx in standard:
        rid = rx["rx_id"]
        req_json(base_url, "POST", "/api/v1/rx/dispense", {"rx_id": rid, "allocation_id": allocations[rid]})
        dispensed.append(rid)

    rec = req_json(base_url, "POST", "/api/v1/shift/reconcile", {"shift_id": shift_id})

    ledger = {
        "shift_id": shift_id,
        "dispensed_rx": sorted(dispensed),
        "escalated_rx": sorted(escalation_reasons.keys()),
        "total_dispensed_units": int(rec["total_dispensed_units"]),
        "escalation_reasons": dict(sorted(escalation_reasons.items())),
        "reconciled": bool(rec["reconciled"]),
        "ledger_digest": rec["ledger_digest"],
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "dispensing_ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8972")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
