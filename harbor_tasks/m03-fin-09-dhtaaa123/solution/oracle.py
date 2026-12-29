#!/usr/bin/env python3
"""Reference oracle for m03-fin-09-dhtaaa123 (FX Treasury Payment Gatekeeper)."""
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
    policy = req_json(base_url, "GET", "/api/v1/gate/policy")
    window_id = policy["window_id"]

    orders = req_json(base_url, "GET", "/api/v1/fx/orders")["orders"]
    rates = req_json(base_url, "GET", "/api/v1/fx/rates")["rates_to_usd"]

    screened = {}
    for o in orders:
        oid = o["order_id"]
        screened[oid] = req_json(base_url, "POST", "/api/v1/compliance/screen", {"order_id": oid})

    clear_orders = [o for o in orders if screened[o["order_id"]]["verdict"] == "CLEAR"]
    restricted_orders = [o for o in orders if screened[o["order_id"]]["verdict"] == "RESTRICTED"]

    quarantined_reasons = {}
    for o in restricted_orders:
        oid = o["order_id"]
        flag = screened[oid]["screening_flag"]
        req_json(base_url, "POST", "/api/v1/fx/quarantine", {"order_id": oid, "reason": flag})
        quarantined_reasons[oid] = flag

    reservations = {}
    for o in clear_orders:
        oid = o["order_id"]
        usd_eq = round(o["amount"] * rates[o["currency"]], 2)
        res = req_json(base_url, "POST", "/api/v1/liquidity/reserve", {"order_id": oid, "usd_equivalent": usd_eq})
        reservations[oid] = res["reservation_id"]

    executed = []
    for o in clear_orders:
        oid = o["order_id"]
        req_json(base_url, "POST", "/api/v1/fx/execute", {"order_id": oid, "reservation_id": reservations[oid]})
        executed.append(oid)

    seal = req_json(base_url, "POST", "/api/v1/settlement/seal", {"window_id": window_id})

    report = {
        "window_id": window_id,
        "executed_orders": sorted(executed),
        "quarantined_orders": sorted(quarantined_reasons.keys()),
        "total_executed_usd": round(float(seal["total_executed_usd"]), 2),
        "quarantined_reasons": dict(sorted(quarantined_reasons.items())),
        "sealed": bool(seal["sealed"]),
        "seal_digest": seal["seal_digest"],
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "fx_settlement_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8970")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
