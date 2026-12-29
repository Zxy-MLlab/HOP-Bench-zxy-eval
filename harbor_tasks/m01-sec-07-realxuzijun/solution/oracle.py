#!/usr/bin/env python3
"""Reference oracle for m01-sec-07-realxuzijun."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9013")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call(a.base_url, "GET", "/api/lease/policy")
    cl_resp = call(a.base_url, "GET", "/api/lease/clusters")
    clusters = {
        c["cluster_id"]: {"quota": int(c["revocation_quota"]), "stale": int(c["stale_leases"])}
        for c in cl_resp["clusters"]
    }

    while True:
        ren_resp = call(a.base_url, "GET", "/api/lease/renewals")
        renewals = ren_resp["renewals"]
        for ev in renewals:
            rid = ev["renewal_id"]
            target = ev["cluster_id"]
            units = int(ev["renewed_leases"])
            call(a.base_url, "POST", "/api/lease/quarantine-sidecar", {"renewal_id": rid})
            clusters[target]["stale"] += units

        for ev in renewals:
            rid = ev["renewal_id"]
            target = ev["cluster_id"]
            units = int(ev["renewed_leases"])
            candidates = [
                (v["quota"] - v["stale"], cid)
                for cid, v in clusters.items()
                if cid != target and (v["quota"] - v["stale"]) >= units
            ]
            candidates.sort(key=lambda x: (-x[0], x[1]))
            donor = candidates[0][1]

            call(
                a.base_url,
                "POST",
                "/api/lease/rebalance-quota",
                {"renewal_id": rid, "donor_cluster": donor, "quota_units": units},
            )
            clusters[donor]["quota"] -= units
            clusters[target]["quota"] += units

        adv = call(a.base_url, "POST", "/api/lease/advance", {})
        if adv.get("converged") is True:
            break

    status = call(a.base_url, "GET", "/api/lease/convergence-status")
    assert status.get("ready_to_seal") is True
    sealed = call(a.base_url, "POST", "/api/lease/seal", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "lease_revocation_report.json").write_text(
        json.dumps(sealed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
