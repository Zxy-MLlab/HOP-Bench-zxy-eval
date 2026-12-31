#!/usr/bin/env python3
"""Reference oracle for m06-med-03-felix-robot (Radiology Contrast-Agent 2PC Dispatch)."""
from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9022")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    st, orders_resp = req_json(a.base_url, "GET", "/api/rad/orders")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/rad/vault")
    assert st == 200

    orders = orders_resp["orders"]
    cleared = [o for o in orders if o["clearance_status"] == "CLEARED"]
    blocked = sorted(o["order_id"] for o in orders if o["clearance_status"] != "CLEARED")

    for o in cleared:
        st, _ = req_json(a.base_url, "POST", "/api/rad/allocate", {"order_id": o["order_id"]})
        assert st == 200

    tickets: dict[str, str] = {}
    need_reconcile = False
    for o in cleared:
        oid = o["order_id"]
        st, resp = req_json(a.base_url, "POST", "/api/rad/dispatch", {"order_id": oid, "version": o.get("version", 1)})
        if st == 200:
            tickets[oid] = resp["dispatch_ticket"]
        elif st == 503:
            st2, resp2 = req_json(a.base_url, "POST", "/api/rad/dispatch", {"order_id": oid, "version": o.get("version", 1)})
            assert st2 == 200
            tickets[oid] = resp2["dispatch_ticket"]
        elif st == 409 and resp.get("error") == "stale_order_version":
            st_r, fresh = req_json(a.base_url, "GET", "/api/rad/orders")
            assert st_r == 200
            new_ver = next(x["version"] for x in fresh["orders"] if x["order_id"] == oid)
            st2, resp2 = req_json(a.base_url, "POST", "/api/rad/dispatch", {"order_id": oid, "version": new_ver})
            assert st2 == 200
            tickets[oid] = resp2["dispatch_ticket"]
        elif st == 504:
            need_reconcile = True
        else:
            raise RuntimeError(f"Unexpected dispatch response for {oid}: {st} {resp}")

    if need_reconcile:
        st, ledger = req_json(a.base_url, "GET", "/api/rad/dispatched")
        assert st == 200
        for row in ledger["dispatched"]:
            tickets[row["order_id"]] = row["dispatch_ticket"]

    st, closed = req_json(a.base_url, "POST", "/api/rad/close-queue", {})
    assert st == 200

    report = {
        "task_id": "m06-med-03-felix-robot",
        "queue_id": orders_resp["queue_id"],
        "dispatched_orders": sorted(tickets.keys()),
        "renal_blocked_orders": blocked,
        "dispatch_tickets": {k: tickets[k] for k in sorted(tickets)},
        "total_volume_ml": closed["total_volume_ml"],
        "ris_seal": closed["ris_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "contrast_dispatch_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
