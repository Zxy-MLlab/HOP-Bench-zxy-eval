#!/usr/bin/env python3
"""Reference oracle for m01-med-05-kindness-7."""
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

def req(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    r = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with _hop_urlopen_retry(r, timeout=10) as resp:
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
    st, tl = _j("GET", '/api/surge/transfers')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'XFR-W2-ICU':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/surge/transfers/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/surge/transfers/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/surge/transfers/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/surge/transfers/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9007")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    req(a.base_url, "GET", "/api/surge/status")
    req(a.base_url, "GET", "/api/surge/hospitals")

    _hop_stage = [1]
    while True:
        evs = req(a.base_url, "GET", "/api/surge/events")["events"]
        for ev in evs:
            if ev["status"] == "OPEN":
                req(a.base_url, "POST", "/api/surge/ack-event", {"event_id": ev["event_id"]})
        for ev in evs:
            req(
                a.base_url,
                "POST",
                "/api/surge/transfer",
                {
                    "event_id": ev["event_id"],
                    "from_hospital": ev["source_hospital"],
                    "to_hospital": ev["recommended_receiver"],
                    "patients": ev["deficit_patients"],
                },
            )
        _hop_drain_tickets(a.base_url, _hop_stage[0])
        adv = req(a.base_url, "POST", "/api/surge/advance", {})
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    rd = req(a.base_url, "GET", "/api/surge/readiness")
    assert rd.get("ready_to_finalize") is True
    _hop_drain_tickets(a.base_url, 3)
    fin = req(a.base_url, "POST", "/api/surge/finalize", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "icu_surge_triage_report.json").write_text(
        json.dumps(fin, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
