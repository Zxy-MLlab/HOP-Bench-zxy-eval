#!/usr/bin/env python3
"""Reference oracle for m01-fin-02-renpeng (invokes zero-secret thin CLI fut-rebal)."""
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
        _out = (_p.stdout or "") + (_p.stderr or "")
        if _p.returncode != 0 and ("transient_busy" in _out or "retryable" in _out):
            _tm.sleep(0.02)
            continue
        if want_check and _p.returncode != 0:
            raise subprocess.CalledProcessError(_p.returncode, cmd, _p.stdout, _p.stderr)
        return _p
    if want_check and _p.returncode != 0:
        raise subprocess.CalledProcessError(_p.returncode, cmd, _p.stdout, _p.stderr)
    return _p

def run_cli(cli_path: Path, base_url: str, *args: str) -> dict:
    env = os.environ.copy()
    env["FUT_REBAL_URL"] = base_url
    proc = _hop_subproc_retry(
        [sys.executable, "-B", str(cli_path), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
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
    st, tl = _j("GET", '/api/rebal/vouchers')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'VCH-R2-CLR':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/rebal/vouchers/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/rebal/vouchers/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/rebal/vouchers/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/rebal/vouchers/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    _hop_stage = [1]
    default_cli = Path("/usr/local/bin/fut-rebal")
    if not default_cli.exists():
        default_cli = Path(__file__).resolve().parent.parent / "environment/cli/fut-rebal"

    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9002")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", type=Path, default=default_cli)
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    run_cli(args.cli, args.base_url, "rules")

    while True:
        pool = run_cli(args.cli, args.base_url, "pool")
        cur_round = int(pool["round"])
        members = pool["members"]

        for m in members:
            if m["status"] == "ACTIVE" and int(m["stale_flag"]) == 1:
                run_cli(args.cli, args.base_url, "disqualify", m["member_id"])

        calls: dict[str, int] = {}
        for m in members:
            if m["status"] != "ACTIVE" or int(m["stale_flag"]) == 1:
                continue
            req = int(m["gross_exposure_k"]) // 2
            deficit = max(0, req - int(m["posted_margin_k"]))
            if deficit > 0:
                calls[m["member_id"]] = deficit

        run_cli(args.cli, args.base_url, "call-margin", "--round", str(cur_round), "--calls-json", json.dumps(calls))
        _hop_drain_tickets(args.base_url, _hop_stage[0])
        adv = run_cli(args.cli, args.base_url, "advance")
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    _hop_drain_tickets(args.base_url, 3)
    closed = run_cli(args.cli, args.base_url, "close")
    deliverable = {
        "pool_id": closed["pool_id"],
        "rounds_executed": closed["rounds_executed"],
        "active_members": closed["active_members"],
        "disqualified_members": closed["disqualified_members"],
        "total_margin_called_k": closed["total_margin_called_k"],
        "final_active_posted_k": closed["final_active_posted_k"],
        "converged": closed["converged"],
        "closed": closed["closed"],
        "rebalance_checksum": closed["rebalance_checksum"],
    }
    (args.workspace / "futures_margin_rebalance.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
