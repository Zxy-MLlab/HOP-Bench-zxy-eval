#!/usr/bin/env python3
"""Reference oracle for m06-med-16-kindness-7 (Clinical Trial Randomization Drug-Kit 2PC Shipment)."""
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
    ap.add_argument("--base-url", default="http://127.0.0.1:9024")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    st, sites_resp = req_json(a.base_url, "GET", "/api/rand/sites")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/rand/depot-stock")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/rand/cold-chain-policy")
    assert st == 200

    sites = sites_resp["sites"]
    active = [s for s in sites if s["irb_status"] == "ACTIVE"]
    suspended = sorted(s["site_id"] for s in sites if s["irb_status"] != "ACTIVE")

    for s in active:
        st, _ = req_json(a.base_url, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        assert st == 200

    waybills: dict[str, str] = {}
    need_reconcile = False
    for s in active:
        sid = s["site_id"]
        etag = s["etag"]
        st, resp = req_json(a.base_url, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
        if st == 200:
            waybills[sid] = resp["waybill_id"]
        elif st == 503:
            need_reconcile = True
            st2, resp2 = req_json(a.base_url, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            assert st2 == 200
            waybills[sid] = resp2["waybill_id"]
        elif st == 504:
            need_reconcile = True
        elif st == 409 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            st_r, fresh_sites = req_json(a.base_url, "GET", "/api/rand/sites")
            assert st_r == 200
            fresh_etag = next(x["etag"] for x in fresh_sites["sites"] if x["site_id"] == sid)
            st2, resp2 = req_json(
                a.base_url,
                "POST",
                "/api/rand/ship",
                {"site_id": sid, "etag": fresh_etag},
            )
            assert st2 == 200
            waybills[sid] = resp2["waybill_id"]
        else:
            raise RuntimeError(f"Unexpected ship response for {sid}: {st} {resp}")

    if need_reconcile:
        st, ledger = req_json(a.base_url, "GET", "/api/rand/shipment-ledger")
        assert st == 200
        for row in ledger["shipments"]:
            waybills[row["site_id"]] = row["waybill_id"]

    st, fin = req_json(a.base_url, "POST", "/api/rand/finalize-wave", {})
    assert st == 200

    deliverable = {
        "task_id": "m06-med-16-kindness-7",
        "protocol_id": sites_resp["protocol_id"],
        "shipped_sites": sorted(waybills.keys()),
        "suspended_skipped_sites": suspended,
        "waybill_map": {k: waybills[k] for k in sorted(waybills)},
        "total_kits_shipped": fin["total_kits_shipped"],
        "gcp_wave_seal": fin["gcp_wave_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "rand_kit_shipment_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
