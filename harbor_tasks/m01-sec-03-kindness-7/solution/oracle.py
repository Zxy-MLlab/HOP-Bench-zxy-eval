#!/usr/bin/env python3
"""Reference oracle for m01-sec-03-kindness-7 (Firewall Token-Bucket Convergence Loop)."""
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

def api(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else (b"{}" if method == "POST" else None)
    headers = {"Content-Type": "application/json"} if method == "POST" else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with _hop_urlopen_retry(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))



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
    st, tl = _j("GET", '/api/v1/policy-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'POL-W2-NAT':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/v1/policy-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/v1/policy-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/v1/policy-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/v1/policy-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9011")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    api(a.base_url, "GET", "/api/v1/policy")
    api(a.base_url, "GET", "/api/v1/gateways")

    _hop_stage = [1]
    while True:
        cur = api(a.base_url, "GET", "/api/v1/waves/current")
        orders = cur.get("orders", [])
        for o in orders:
            if o["op"] == "clawback" and not o["applied"]:
                api(a.base_url, "POST", f"/api/v1/gateways/{o['gateway_id']}/clawback", {"krps": o["krps"]})
        for o in orders:
            if o["op"] == "boost" and not o["applied"]:
                api(a.base_url, "POST", f"/api/v1/gateways/{o['gateway_id']}/boost", {"krps": o["krps"]})
        _hop_drain_tickets(a.base_url, _hop_stage[0])
        adv = api(a.base_url, "POST", "/api/v1/waves/advance")
        _hop_stage[0] += 1
        if adv.get("converged"):
            break

    ready = api(a.base_url, "GET", "/api/v1/policy/readiness")
    assert ready.get("ready_to_commit") is True
    _hop_drain_tickets(a.base_url, 3)
    committed = api(a.base_url, "POST", "/api/v1/policy/commit")

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "firewall_bucket_plan.json").write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
