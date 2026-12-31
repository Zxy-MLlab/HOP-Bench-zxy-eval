#!/usr/bin/env python3
"""Reference oracle for m01-med-07-fyzev."""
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

def run_cli(cli: str, base_url: str, args: list[str]) -> dict:
    env = os.environ.copy()
    env["VAX_LOOP_URL"] = base_url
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
    st, tl = _j("GET", '/api/vax/cold-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'CLD-W2-LOT':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/vax/cold-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/vax/cold-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/vax/cold-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/vax/cold-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/vax-loop")
    ap.add_argument("--base-url", default="http://127.0.0.1:9008")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    run_cli(a.cli, a.base_url, ["campaign-info"])
    run_cli(a.cli, a.base_url, ["clinics"])

    _hop_stage = [1]
    while True:
        excs = run_cli(a.cli, a.base_url, ["excursions"])["excursions"]
        for ex in excs:
            if ex["status"] == "REPORTED":
                run_cli(a.cli, a.base_url, ["quarantine-lot", "--excursion", ex["excursion_id"]])
        for ex in excs:
            run_cli(
                a.cli,
                a.base_url,
                [
                    "rebalance",
                    "--excursion", ex["excursion_id"],
                    "--from-clinic", ex["donor_clinic"],
                    "--to-clinic", ex["clinic_id"],
                    "--doses", str(ex["spoiled_doses"]),
                ],
            )
        _hop_drain_tickets(a.base_url, _hop_stage[0])
        adv = run_cli(a.cli, a.base_url, ["advance"])
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    vc = run_cli(a.cli, a.base_url, ["verify-coldchain"])
    assert vc.get("ready_to_seal") is True
    _hop_drain_tickets(a.base_url, 3)
    sealed = run_cli(a.cli, a.base_url, ["seal-quota"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "vaccine_quota_reconciliation.json").write_text(
        json.dumps(sealed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
