#!/usr/bin/env python3
"""Reference oracle for m06-sec-15-dhtaaa123 (Cloud DNSSEC Zone-Key Rollover 2PC Publication)."""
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
    ap.add_argument("--base-url", default="http://127.0.0.1:9028")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    st, zones_resp = req_json(a.base_url, "GET", "/api/dns/zones")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/dns/parent-delegation")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/dns/ttl-window")
    assert st == 200
    st, _ = req_json(a.base_url, "GET", "/api/dns/ksk-inventory")
    assert st == 200

    zones = zones_resp["zones"]
    eligible = [z for z in zones if z["rollover_status"] == "ELIGIBLE"]
    locked = sorted(z["zone_id"] for z in zones if z["rollover_status"] != "ELIGIBLE")

    for z in eligible:
        st, _ = req_json(a.base_url, "POST", "/api/dns/stage-zsk", {"zone_id": z["zone_id"]})
        assert st == 200

    digests: dict[str, str] = {}
    need_reconcile = False
    for z in eligible:
        zid = z["zone_id"]
        etag = z["etag"]
        st, resp = req_json(a.base_url, "POST", "/api/dns/publish-ds", {"zone_id": zid, "etag": etag})
        if st == 200:
            digests[zid] = resp["ds_digest"]
        elif st == 503:
            need_reconcile = True
            st2, resp2 = req_json(a.base_url, "POST", "/api/dns/publish-ds", {"zone_id": zid, "etag": etag})
            assert st2 == 200
            digests[zid] = resp2["ds_digest"]
        elif st == 504:
            need_reconcile = True
        elif st == 409 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            st_r, fresh_zones = req_json(a.base_url, "GET", "/api/dns/zones")
            assert st_r == 200
            fresh_etag = next(x["etag"] for x in fresh_zones["zones"] if x["zone_id"] == zid)
            st2, resp2 = req_json(
                a.base_url,
                "POST",
                "/api/dns/publish-ds",
                {"zone_id": zid, "etag": fresh_etag},
            )
            assert st2 == 200
            digests[zid] = resp2["ds_digest"]
        else:
            raise RuntimeError(f"Unexpected publish response for {zid}: {st} {resp}")

    if need_reconcile:
        st, ledger = req_json(a.base_url, "GET", "/api/dns/ds-ledger")
        assert st == 200
        for row in ledger["publications"]:
            digests[row["zone_id"]] = row["ds_digest"]

    st, sealed = req_json(a.base_url, "POST", "/api/dns/seal-rollover", {})
    assert st == 200

    deliverable = {
        "task_id": "m06-sec-15-dhtaaa123",
        "registry_batch": zones_resp["registry_batch"],
        "published_zones": sorted(digests.keys()),
        "locked_skipped_zones": locked,
        "ds_digest_map": {k: digests[k] for k in sorted(digests)},
        "total_ds_records_published": sealed["total_ds_records_published"],
        "rollover_attestation": sealed["rollover_attestation"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "dnssec_rollover_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
