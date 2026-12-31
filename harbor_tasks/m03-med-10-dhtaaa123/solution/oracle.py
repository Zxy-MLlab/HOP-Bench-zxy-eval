#!/usr/bin/env python3
"""Reference oracle for m03-med-10-dhtaaa123 (Controlled Substance Pharmacy Dispenser)."""
from __future__ import annotations

import argparse
import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path


def req_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_with_lease(base_url: str, path: str, payload: dict) -> dict:
    try:
        return req_json(base_url, "POST", path, payload)
    except urllib.error.HTTPError as err:
        if err.code == 403:
            err_body = json.loads(err.read().decode("utf-8"))
            if err_body.get("error") == "scope_denied" and err_body.get("reason") == "write_lease_expired":
                req_json(base_url, "GET", "/api/v1/dispensary/policy")
                return req_json(base_url, "POST", path, payload)
        raise


def fetch_all_queue(base_url: str) -> list[dict]:
    queue: list[dict] = []
    pg = 1
    while True:
        path = "/api/v1/rx/queue" if pg == 1 else f"/api/v1/rx/queue?page={pg}"
        resp = req_json(base_url, "GET", path)
        queue.extend(resp["prescriptions"])
        if not resp.get("has_more"):
            break
        pg += 1
    return queue


def run_oracle(base_url: str, workspace: Path) -> None:
    policy = req_json(base_url, "GET", "/api/v1/dispensary/policy")
    shift_id = policy["shift_id"]

    queue = fetch_all_queue(base_url)

    for rx in queue:
        post_with_lease(base_url, "/api/v1/dea/verify", {"rx_id": rx["rx_id"]})

    for rx in queue:
        post_with_lease(base_url, "/api/v1/pdmp/check", {"rx_id": rx["rx_id"]})

    mme_results = {}
    for rx in queue:
        rid = rx["rx_id"]
        mme_results[rid] = post_with_lease(base_url, "/api/v1/mme/assess", {"rx_id": rid})

    overcap = [rx for rx in queue if mme_results[rx["rx_id"]]["cap_status"] == "OVER_CAP"]
    standard = [rx for rx in queue if mme_results[rx["rx_id"]]["cap_status"] == "WITHIN_CAP"]

    escalation_reasons = {}
    for rx in overcap:
        rid = rx["rx_id"]
        reason = mme_results[rid]["cap_reason"]
        post_with_lease(base_url, "/api/v1/rx/escalate", {"rx_id": rid, "reason": reason})
        escalation_reasons[rid] = reason

    allocations = {}
    for rx in standard:
        rid = rx["rx_id"]
        alloc = post_with_lease(base_url, "/api/v1/vault/allocate", {"rx_id": rid})
        allocations[rid] = alloc["allocation_id"]

    dispensed = []
    for rx in standard:
        rid = rx["rx_id"]
        post_with_lease(base_url, "/api/v1/rx/dispense", {"rx_id": rid, "allocation_id": allocations[rid]})
        dispensed.append(rid)

    try:
        rec = req_json(base_url, "POST", "/api/v1/shift/reconcile", {"shift_id": shift_id})
    except urllib.error.HTTPError as err:
        if err.code == 403:
            err_body = json.loads(err.read().decode("utf-8"))
            if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
                tok = req_json(base_url, "GET", "/api/v1/dispensary/policy")["elevation_token"]
                digest = hashlib.sha256(
                    f"{tok}:m03-med-10-dhtaaa123:commit".encode("utf-8")
                ).hexdigest()[:16]
                rec = req_json(
                    base_url,
                    "POST",
                    "/api/v1/shift/reconcile",
                    {"shift_id": shift_id, "elevation_token": tok, "scope_digest": digest},
                )
            else:
                raise
        else:
            raise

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
