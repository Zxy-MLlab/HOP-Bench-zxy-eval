#!/usr/bin/env python3
"""Reference oracle for m01-sec-03-renpeng (Zero-Trust Micro-Segmentation Quarantine Loop)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path



def _hop_subproc_retry(cmd, **kw):
    import time as _tm
    kw_no_check = dict(kw)
    want_check = kw_no_check.pop("check", False)
    for _ in range(4):
        _p = subprocess.run(cmd, **kw_no_check)
        if _p.returncode != 0 and ("transient_busy" in (_p.stdout or "") or "retryable" in (_p.stdout or "")):
            _tm.sleep(0.02)
            continue
        if want_check and _p.returncode != 0:
            raise subprocess.CalledProcessError(_p.returncode, cmd, _p.stdout, _p.stderr)
        return _p
    if want_check and _p.returncode != 0:
        raise subprocess.CalledProcessError(_p.returncode, cmd, _p.stdout, _p.stderr)
    return _p

def call_cli(cli: str, base_url: str | None, args: list[str]) -> dict:
    env = os.environ.copy()
    if base_url:
        env["SEG_LOOP_URL"] = base_url
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    p = _hop_subproc_retry(cmd, env=env, capture_output=True, text=True, check=True)
    return json.loads(p.stdout)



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
    st, tl = _j("GET", '/api/seg/vlan-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'SEG-W2-ISO':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/seg/vlan-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/seg/vlan-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/seg/vlan-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/seg/vlan-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/seg-loop")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call_cli(a.cli, a.base_url, ["posture"])
    call_cli(a.cli, a.base_url, ["zones"])

    import os as _os
    _hop_url = a.base_url or _os.environ.get("SEG_LOOP_URL") or "http://127.0.0.1:9012"
    _hop_stage = [1]
    while True:
        deps = call_cli(a.cli, a.base_url, ["dependencies"])
        actions = deps.get("actions", [])
        for act in actions:
            if act["action"] == "release" and not act["done"]:
                call_cli(a.cli, a.base_url, ["release", "--zone", act["zone_id"]])
        for act in actions:
            if act["action"] == "quarantine" and not act["done"]:
                call_cli(a.cli, a.base_url, ["quarantine", "--zone", act["zone_id"]])
        _hop_drain_tickets(_hop_url, _hop_stage[0])
        adv = call_cli(a.cli, a.base_url, ["advance"])
        _hop_stage[0] += 1
        if adv.get("converged"):
            break

    chk = call_cli(a.cli, a.base_url, ["audit-ready"])
    assert chk.get("ready_to_certify") is True
    _hop_drain_tickets(_hop_url, 3)
    cert = call_cli(a.cli, a.base_url, ["certify"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "microseg_quarantine_ledger.json").write_text(json.dumps(cert, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
