#!/usr/bin/env python3
"""Reference oracle for m06-med-10-dhtaaa123."""
from __future__ import annotations
import json, urllib.error, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8968"


def api(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def main() -> None:
    orders = api("GET", "/api/blood/orders")[1]["orders"]
    api("GET", "/api/blood/inventory")
    excluded = sorted(o["order_id"] for o in orders if o["crossmatch"] != "COMPATIBLE")
    receipts: dict[str, str] = {}
    for o in orders:
        if o["crossmatch"] != "COMPATIBLE":
            continue
        oid = o["order_id"]
        st, resp = api("POST", "/api/blood/dispatch", {"order_id": oid})
        if st == 200:
            receipts[oid] = resp["receipt"]
        elif st == 503:
            st2, resp2 = api("POST", "/api/blood/dispatch", {"order_id": oid})
            assert st2 == 200, resp2
            receipts[oid] = resp2["receipt"]
        elif st == 504:
            dispatched = {d["order_id"]: d["receipt"] for d in api("GET", "/api/blood/dispatches")[1]["dispatches"]}
            if oid in dispatched:
                receipts[oid] = dispatched[oid]
            else:
                st2, resp2 = api("POST", "/api/blood/dispatch", {"order_id": oid})
                assert st2 == 200, resp2
                receipts[oid] = resp2["receipt"]
        elif st == 409 and resp.get("error") == "stale_version_conflict":
            etag = api("GET", "/api/blood/dispatches")[1]["etag"]
            st2, resp2 = api("POST", "/api/blood/dispatch", {"order_id": oid, "etag": etag})
            assert st2 == 200, resp2
            receipts[oid] = resp2["receipt"]
        else:
            raise RuntimeError(f"unexpected {st}: {resp}")

    seal = api("POST", "/api/blood/seal", {})[1]
    manifest = {
        "task_id": "m06-med-10-dhtaaa123",
        "dispatched_orders": sorted(receipts.keys()),
        "excluded_orders": excluded,
        "receipts": {k: receipts[k] for k in sorted(receipts)},
        "total_units": seal["total_units"],
        "seal": seal["seal"],
    }
    Path("/workspace/bloodbank_dispatch_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
