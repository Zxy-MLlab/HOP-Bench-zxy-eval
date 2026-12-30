#!/usr/bin/env python3
"""Reference oracle for m01-fin-13-dhtaaa123."""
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

def call_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url.rstrip('/')}{path}", data=data, method=method, headers=headers)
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
    st, tl = _j("GET", '/api/v1/treaty-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'CLM-W2-CED':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/v1/treaty-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/v1/treaty-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/v1/treaty-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/v1/treaty-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9005")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call_json(a.base_url, "GET", "/api/v1/program")
    call_json(a.base_url, "GET", "/api/v1/treaties")

    _hop_stage = [1]
    while True:
        adj = call_json(a.base_url, "GET", "/api/v1/adjustments")
        for cb in adj["clawbacks"]:
            if cb["status"] == "PENDING":
                call_json(a.base_url, "POST", f"/api/v1/treaties/{cb['treaty_id']}/clawback", {})
        for tu in adj["topup_plan"]:
            call_json(a.base_url, "POST", f"/api/v1/treaties/{tu['treaty_id']}/topup", {"amount_usd": tu["amount_usd"]})
        _hop_drain_tickets(a.base_url, _hop_stage[0])
        adv = call_json(a.base_url, "POST", "/api/v1/waves/advance", {})
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    chk = call_json(a.base_url, "GET", "/api/v1/convergence/check")
    assert chk.get("ready_to_close") is True, chk
    _hop_drain_tickets(a.base_url, 3)
    closing = call_json(a.base_url, "POST", "/api/v1/settlement/close", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "cat_reins_settlement.json").write_text(json.dumps(closing, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
