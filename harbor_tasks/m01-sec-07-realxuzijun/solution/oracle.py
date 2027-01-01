#!/usr/bin/env python3
"""Reference oracle for m01-sec-07-realxuzijun (5-round M01-D5 budget convergence)."""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def request_json(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    for _ in range(4):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {}
            if exc.code == 503:
                time.sleep(0.02)
                continue
            return exc.code, parsed
    raise RuntimeError(f"Repeated 503 on {method} {path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9013")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    st, policy = request_json(args.base_url, "GET", "/api/lease/policy")
    assert st == 200, policy
    max_cum = int(policy["max_cumulative_donated_per_cluster"])

    st, cl_resp = request_json(args.base_url, "GET", "/api/lease/clusters")
    assert st == 200, cl_resp
    clusters: dict[str, dict[str, int]] = {
        c["cluster_id"]: {
            "quota": int(c["revocation_quota"]),
            "stale": int(c["stale_leases"]),
            "reserve": int(c["min_reserve"]),
            "donated": 0,
        }
        for c in cl_resp["clusters"]
    }
    transfer_ledger: dict[str, dict[str, Any]] = {}

    cur_round = 1
    while True:
        if cur_round in (3, 5):
            st, d_resp = request_json(args.base_url, "GET", "/api/lease/directives")
            assert st == 200, d_resp
            for dr in d_resp.get("directives", []):
                adj = dr.get("reserve_adjustment")
                if adj and adj["cluster_id"] in clusters:
                    clusters[adj["cluster_id"]]["reserve"] = int(adj["new_min_reserve"])
                ref_rid = dr["ref_renewal_id"]
                orig = transfer_ledger[ref_rid]
                st, rr = request_json(
                    args.base_url,
                    "POST",
                    "/api/lease/retro-reconcile",
                    {
                        "directive_id": dr["directive_id"],
                        "ref_renewal_id": ref_rid,
                        "original_donor": orig["donor_cluster"],
                        "original_units": orig["quota_units"],
                    },
                )
                assert st == 200, rr

        st, ren_resp = request_json(args.base_url, "GET", "/api/lease/renewals")
        assert st == 200, ren_resp
        renewals = ren_resp["renewals"]

        for ev in renewals:
            rid = ev["renewal_id"]
            target = ev["cluster_id"]
            units = int(ev["renewed_leases"])
            st, qr = request_json(args.base_url, "POST", "/api/lease/quarantine-sidecar", {"renewal_id": rid})
            assert st == 200, qr
            clusters[target]["stale"] += units

        for ev in renewals:
            rid = ev["renewal_id"]
            target = ev["cluster_id"]
            units = int(ev["renewed_leases"])
            candidates = []
            for cid, info in clusters.items():
                if cid == target:
                    continue
                avail = info["quota"] - info["stale"] - info["reserve"]
                if avail >= units and (info["donated"] + units) <= max_cum:
                    candidates.append((-avail, info["donated"], cid))
            candidates.sort()
            donor = candidates[0][2]

            st, rb = request_json(
                args.base_url,
                "POST",
                "/api/lease/rebalance-quota",
                {"renewal_id": rid, "donor_cluster": donor, "quota_units": units},
            )
            assert st == 200, rb
            clusters[donor]["quota"] -= units
            clusters[donor]["donated"] += units
            clusters[target]["quota"] += units
            transfer_ledger[rid] = {"donor_cluster": donor, "quota_units": units}

        st, adv = request_json(args.base_url, "POST", "/api/lease/advance", {})
        assert st == 200, adv
        if adv.get("converged") is True:
            break
        cur_round = int(adv["advanced_to_round"])

    st, status = request_json(args.base_url, "GET", "/api/lease/convergence-status")
    assert st == 200 and status.get("ready_to_seal") is True, status

    st, sealed = request_json(args.base_url, "POST", "/api/lease/seal", {})
    assert st == 200, sealed

    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "lease_revocation_report.json").write_text(
        json.dumps(sealed, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
