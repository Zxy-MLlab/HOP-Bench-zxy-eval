#!/usr/bin/env python3
"""Reference oracle for m01-sec-19-ricardoyang210-glitch."""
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
    st, tl = _j("GET", '/api/dep/attest-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'PKG-W2-SBOM':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/dep/attest-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/dep/attest-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/dep/attest-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/dep/attest-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9015")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call(a.base_url, "GET", "/api/dep/manifest")
    repos_resp = call(a.base_url, "GET", "/api/dep/repos")
    repos = {
        r["repo_id"]: {"slots": int(r["runner_slots"]), "req": int(r["required_slots"])}
        for r in repos_resp["repos"]
    }

    _hop_stage = [1]
    while True:
        reg_resp = call(a.base_url, "GET", "/api/dep/regressions")
        regs = reg_resp["regressions"]
        for ev in regs:
            cid = ev["cve_id"]
            target = ev["target_repo"]
            extra = int(ev["extra_slots"])
            call(a.base_url, "POST", "/api/dep/pin-patch", {"cve_id": cid})
            repos[target]["req"] += extra

        for ev in regs:
            cid = ev["cve_id"]
            target = ev["target_repo"]
            extra = int(ev["extra_slots"])
            candidates = [
                (v["slots"] - v["req"], rid)
                for rid, v in repos.items()
                if rid != target and (v["slots"] - v["req"]) >= extra
            ]
            candidates.sort(key=lambda x: (-x[0], x[1]))
            donor = candidates[0][1]

            call(
                a.base_url,
                "POST",
                "/api/dep/reallocate-runners",
                {"cve_id": cid, "from_repo": donor, "slots": extra},
            )
            repos[donor]["slots"] -= extra
            repos[target]["slots"] += extra

        _hop_drain_tickets(a.base_url, _hop_stage[0])
        adv = call(a.base_url, "POST", "/api/dep/advance-wave", {})
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    gate = call(a.base_url, "GET", "/api/dep/convergence-gate")
    assert gate.get("ready_to_release") is True
    _hop_drain_tickets(a.base_url, 3)
    released = call(a.base_url, "POST", "/api/dep/release-wave", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "dep_patch_convergence.json").write_text(
        json.dumps(released, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
