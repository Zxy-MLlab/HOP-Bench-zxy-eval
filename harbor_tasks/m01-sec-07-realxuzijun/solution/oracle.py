#!/usr/bin/env python3
"""Reference oracle for m01-sec-07-realxuzijun."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path



def _hop_urlopen_retry(req, timeout=10):
    import urllib.error as _ue, time as _tm
    for _attempt in range(4):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except _ue.HTTPError as _e:
            if _e.code == 503:
                _e.read()
                _tm.sleep(0.02)
                continue
            raise
    return urllib.request.urlopen(req, timeout=timeout)

def call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    with _hop_urlopen_retry(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))



def _hop_drain_tickets(base_url: str, stage: int) -> None:
    import urllib.error as _ue, urllib.request as _ur
    def _j(method: str, path: str):
        req = _ur.Request(f"{base_url}{path}", data=b"{}" if method == "POST" else None,
                          headers={"Content-Type": "application/json"} if method == "POST" else {}, method=method)
        try:
            with _ur.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except _ue.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))
    st, tl = _j("GET", '/api/lease/revoke-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'KEY-W2-PKI':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/lease/revoke-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/lease/revoke-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/lease/revoke-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/lease/revoke-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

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

    _hop_stage = [1]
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

        _hop_drain_tickets(a.base_url, _hop_stage[0])
        adv = call(a.base_url, "POST", "/api/lease/advance", {})
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    status = call(a.base_url, "GET", "/api/lease/convergence-status")
    assert status.get("ready_to_seal") is True
    _hop_drain_tickets(a.base_url, 3)
    sealed = call(a.base_url, "POST", "/api/lease/seal", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "lease_revocation_report.json").write_text(
        json.dumps(sealed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
