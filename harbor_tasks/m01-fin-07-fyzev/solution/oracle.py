#!/usr/bin/env python3
"""Reference oracle for m01-fin-07-fyzev."""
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

def run_cli(cli_cmd: list[str], args: list[str], env: dict[str, str]) -> dict:
    proc = _hop_subproc_retry(cli_cmd + args, env=env, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)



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
    st, tl = _j("GET", '/api/drawdown/tranches')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'TRN-W2-REL':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/drawdown/tranches/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/drawdown/tranches/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/drawdown/tranches/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/drawdown/tranches/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/rev-draw")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--base-url", default="")
    a = ap.parse_args()

    env = os.environ.copy()
    if a.base_url:
        env["REV_DRAW_URL"] = a.base_url

    cli_cmd = [sys.executable, "-B", a.cli] if a.cli.endswith(".py") else [a.cli]

    run_cli(cli_cmd, ["facility"], env)
    run_cli(cli_cmd, ["lenders"], env)

    _hop_url = a.base_url or env.get("REV_DRAW_URL") or "http://127.0.0.1:9004"
    _hop_stage = [1]
    while True:
        ev = run_cli(cli_cmd, ["events"], env)
        for cb in ev["clawbacks"]:
            if cb["status"] == "PENDING":
                run_cli(cli_cmd, ["clawback", "--lender", cb["lender_id"]], env)
        for tgt in ev["reallocation_targets"]:
            run_cli(cli_cmd, ["reallocate", "--lender", tgt["lender_id"], "--amount", str(tgt["recommended_usd"])], env)
        _hop_drain_tickets(_hop_url, _hop_stage[0])
        adv = run_cli(cli_cmd, ["advance"], env)
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    ver = run_cli(cli_cmd, ["verify"], env)
    assert ver.get("ready_to_finalize") is True, ver
    _hop_drain_tickets(_hop_url, 3)
    fin = run_cli(cli_cmd, ["finalize"], env)

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "drawdown_convergence_summary.json").write_text(json.dumps(fin, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
