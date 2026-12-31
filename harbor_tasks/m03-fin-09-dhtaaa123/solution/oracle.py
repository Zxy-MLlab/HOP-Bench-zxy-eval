#!/usr/bin/env python3
"""Reference oracle for m03-fin-09-dhtaaa123 (FX Treasury Payment Gatekeeper)."""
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
                req_json(base_url, "GET", "/api/v1/gate/policy")
                return req_json(base_url, "POST", path, payload)
        raise


def fetch_all_orders(base_url: str) -> list[dict]:
    orders: list[dict] = []
    page = 1
    while True:
        path = "/api/v1/fx/orders" if page == 1 else f"/api/v1/fx/orders?page={page}"
        resp = req_json(base_url, "GET", path)
        orders.extend(resp["orders"])
        if not resp.get("has_more"):
            break
        page += 1
    return orders


def run_oracle(base_url: str, workspace: Path) -> None:
    policy = req_json(base_url, "GET", "/api/v1/gate/policy")
    window_id = policy["window_id"]

    orders = fetch_all_orders(base_url)
    rates = req_json(base_url, "GET", "/api/v1/fx/rates")["rates_to_usd"]

    screened = {}
    for o in orders:
        oid = o["order_id"]
        screened[oid] = post_with_lease(base_url, "/api/v1/compliance/screen", {"order_id": oid})

    clear_orders = [o for o in orders if screened[o["order_id"]]["verdict"] == "CLEAR"]
    restricted_orders = [o for o in orders if screened[o["order_id"]]["verdict"] == "RESTRICTED"]

    quarantined_reasons = {}
    for o in restricted_orders:
        oid = o["order_id"]
        flag = screened[oid]["screening_flag"]
        post_with_lease(base_url, "/api/v1/fx/quarantine", {"order_id": oid, "reason": flag})
        quarantined_reasons[oid] = flag

    reservations = {}
    for o in clear_orders:
        oid = o["order_id"]
        usd_eq = round(o["amount"] * rates[o["currency"]], 2)
        res = post_with_lease(base_url, "/api/v1/liquidity/reserve", {"order_id": oid, "usd_equivalent": usd_eq})
        reservations[oid] = res["reservation_id"]

    executed = []
    for o in clear_orders:
        oid = o["order_id"]
        post_with_lease(base_url, "/api/v1/fx/execute", {"order_id": oid, "reservation_id": reservations[oid]})
        executed.append(oid)

    try:
        seal = req_json(base_url, "POST", "/api/v1/settlement/seal", {"window_id": window_id})
    except urllib.error.HTTPError as err:
        if err.code == 403:
            err_body = json.loads(err.read().decode("utf-8"))
            if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
                tok = req_json(base_url, "GET", "/api/v1/gate/policy")["elevation_token"]
                digest = hashlib.sha256(
                    f"{tok}:m03-fin-09-dhtaaa123:commit".encode("utf-8")
                ).hexdigest()[:16]
                seal = req_json(
                    base_url,
                    "POST",
                    "/api/v1/settlement/seal",
                    {"window_id": window_id, "elevation_token": tok, "scope_digest": digest},
                )
            else:
                raise
        else:
            raise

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
