#!/usr/bin/env python3
"""Independent dynamic multi-round convergence oracle for m01-fin-15-fyzev."""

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

def req(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with _hop_urlopen_retry(r, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))



def _hop_drain_wire(base_url: str, stage: int) -> None:
    import urllib.error as _ue, urllib.request as _ur
    def _j(m, p):
        req = _ur.Request(f"{base_url}{p}", data=b"{}" if m == "POST" else None, headers={"Content-Type": "application/json"} if m == "POST" else {}, method=m)
        try:
            with _ur.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read().decode("utf-8"))
        except _ue.HTTPError as e: return e.code, json.loads(e.read().decode("utf-8"))
    st, tl = _j("GET", '/api/wire/tickets'); assert st == 200, tl
    for tk in tl["tickets"]:
        tid_ = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"): continue
        if stage == 1 and tid_ == 'WIR-R2-FX': continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/wire/tickets/{tid_}/process")
            if cs == 200: started = True; break
            if cs == 503: fails += 1; continue
            break
        if fails >= 3: assert _j("POST", f"/api/wire/tickets/{tid_}/quarantine")[0] == 200; continue
        if not started: continue
        while True:
            es, ev = _j("GET", f"/api/wire/tickets/{tid_}/events"); assert es == 200
            if ev.get("status") == "STALLED": assert _j("POST", f"/api/wire/tickets/{tid_}/reroute")[0] == 200; continue
            if ev.get("final") is True: break

def main():
    _hst = [1]
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8811")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()
    b = a.base_url.rstrip("/")

    verified_cache = {}
    while True:
        reg = req(f"{b}/api/register")
        rem = reg["remaining"]
        for it in reg["items"]:
            if rem <= 0:
                break
            aid = it["app_id"]
            if it["clawed_back"] or it["deferred"]:
                continue
            need = it["requested"] - it["allocated"]
            if need <= 0:
                continue
            if aid not in verified_cache:
                v = req(f"{b}/api/items/{aid}/verify")["status"]
                if v == "PENDING":
                    req(f"{b}/api/items/{aid}/defer", "POST", {})
                    verified_cache[aid] = "DEFERRED"
                    continue
                verified_cache[aid] = v
            if verified_cache[aid] != "VERIFIED":
                continue
            give = min(need, rem)
            req(f"{b}/api/items/{aid}/allocate", "POST", {"amount": give})
            rem -= give
        _hop_drain_wire(b, _hst[0])
        adv = req(f"{b}/api/round/advance", "POST", {})
        _hst[0] += 1
        if adv.get("converged"):
            break

    _hop_drain_wire(b, 3)
    fin = req(f"{b}/api/register/finalize", "POST", {})
    reg = req(f"{b}/api/register")
    allocated = {it["app_id"]: it["allocated"] for it in reg["items"] if it["allocated"] > 0}
    clawed = sorted(it["app_id"] for it in reg["items"] if it["clawed_back"])
    deferred = sorted(it["app_id"] for it in reg["items"] if it["deferred"])
    rep = {
        "pool_cap": reg["pool_cap"],
        "total_allocated": reg["total_allocated"],
        "allocated": dict(sorted(allocated.items())),
        "clawed_back": clawed,
        "deferred": deferred,
        "receipt": fin["receipt"],
    }
    (a.workspace / "wire_allocation_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
