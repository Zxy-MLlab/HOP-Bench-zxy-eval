#!/usr/bin/env python3
"""Reference oracle for m01-fin-04-kindness-7."""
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

def http_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    with _hop_urlopen_retry(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def compute_quotas(banks: list[dict], ceiling_m: int) -> dict[str, int]:
    ordered = sorted(banks, key=lambda b: (int(b["priority_tier"]), b["bank_id"]))
    rem = ceiling_m
    out: dict[str, int] = {}
    for b in ordered:
        eff = min(int(b["requested_quota_m"]), int(b["hard_cap_m"]))
        alloc = min(rem, eff)
        out[b["bank_id"]] = alloc
        rem -= alloc
    return out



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
    st, tl = _j("GET", '/api/corridor/dispatches')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'DSP-W2-FX':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/corridor/dispatches/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/corridor/dispatches/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/corridor/dispatches/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/corridor/dispatches/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9003")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    http_json(args.base_url, "GET", "/api/corridor/config")

    _hop_stage = [1]
    while True:
        snap = http_json(args.base_url, "GET", "/api/corridor/banks")
        wave = int(snap["wave"])
        ceiling = int(snap["wave_ceiling_m"])
        if wave >= 2:
            http_json(args.base_url, "GET", "/api/corridor/recalls")
        quotas = compute_quotas(snap["banks"], ceiling)
        http_json(args.base_url, "POST", "/api/corridor/quotas", {"wave": wave, "quotas_m": quotas})
        _hop_drain_tickets(args.base_url, _hop_stage[0])
        adv = http_json(args.base_url, "POST", "/api/corridor/waves/advance", {})
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    _hop_drain_tickets(args.base_url, 3)
    sealed = http_json(args.base_url, "POST", "/api/corridor/seal", {})
    deliverable = {
        "corridor_id": sealed["corridor_id"],
        "waves_settled": sealed["waves_settled"],
        "final_ceiling_m": sealed["final_ceiling_m"],
        "residual_cap_m": sealed["residual_cap_m"],
        "recalled_banks": sealed["recalled_banks"],
        "promoted_banks": sealed["promoted_banks"],
        "final_quotas_m": sealed["final_quotas_m"],
        "converged": sealed["converged"],
        "sealed": sealed["sealed"],
        "corridor_seal_digest": sealed["corridor_seal_digest"],
    }
    (args.workspace / "corridor_convergence_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
