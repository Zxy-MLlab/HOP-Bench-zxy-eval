#!/usr/bin/env python3
"""Reference oracle for m06-sec-17-fyzev (SIEM Threat-Intel IOC Feed 2PC Ingestion Recovery)."""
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
    ap.add_argument("--base-url", default="http://127.0.0.1:9030")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    st, bundles_resp = req_json(a.base_url, "GET", "/api/ioc/bundles")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/ioc/confidence-policy")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/ioc/siem-quota")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/ioc/rule-syntax")
    assert st == 200

    bundles = bundles_resp["bundles"]
    verified = [b for b in bundles if b["confidence_tier"] == "VERIFIED_HIGH"]
    quarantined = sorted(b["bundle_id"] for b in bundles if b["confidence_tier"] != "VERIFIED_HIGH")

    for b in verified:
        st, _ = req_json(a.base_url, "POST", "/api/ioc/stage", {"bundle_id": b["bundle_id"]})
        assert st == 200

    ing_ids: dict[str, str] = {}
    need_reconcile = False
    for b in verified:
        bid = b["bundle_id"]
        etag = b["etag"]
        for _ in range(4):
            st, resp = req_json(a.base_url, "POST", "/api/ioc/commit", {"bundle_id": bid, "etag": etag})
            if st == 200:
                ing_ids[bid] = resp["ingestion_id"]
                break
            if st == 503:
                need_reconcile = True
                continue
            if st == 504:
                need_reconcile = True
                break
            if st == 409 and resp.get("error") == "stale_version_conflict":
                need_reconcile = True
                st_r, fresh_bundles = req_json(a.base_url, "GET", "/api/ioc/bundles")
                assert st_r == 200
                etag = next(x["etag"] for x in fresh_bundles["bundles"] if x["bundle_id"] == bid)
                continue
            raise RuntimeError(f"Unexpected commit response for {bid}: {st} {resp}")

    if need_reconcile:
        st, ledger = req_json(a.base_url, "GET", "/api/ioc/ingest-ledger")
        assert st == 200
        for row in ledger["ingestions"]:
            ing_ids[row["bundle_id"]] = row["ingestion_id"]

    st, act = req_json(a.base_url, "POST", "/api/ioc/activate-ruleset", {})
    assert st == 200

    deliverable = {
        "task_id": "m06-sec-17-fyzev",
        "siem_cluster": bundles_resp["siem_cluster"],
        "ingested_bundles": sorted(ing_ids.keys()),
        "quarantined_low_confidence": quarantined,
        "ingestion_ids": {k: ing_ids[k] for k in sorted(ing_ids)},
        "total_indicators_active": act["total_indicators_active"],
        "ruleset_checkpoint": act["ruleset_checkpoint"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "siem_ioc_ingestion_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
