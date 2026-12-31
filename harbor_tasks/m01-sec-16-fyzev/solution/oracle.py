#!/usr/bin/env python3
"""Reference oracle for m01-sec-16-fyzev (uses soc-loop thin CLI)."""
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

def run_cli(cli_cmd: list[str], env: dict[str, str], *args: str) -> dict:
    proc = _hop_subproc_retry([*cli_cmd, *args], capture_output=True, text=True, env=env, check=True)
    return json.loads(proc.stdout.strip())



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
    st, tl = _j("GET", '/api/soc/triage-tickets')
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == 'INC-W2-EDR':
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/soc/triage-tickets/{tid}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"/api/soc/triage-tickets/{tid}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"/api/soc/triage-tickets/{tid}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"/api/soc/triage-tickets/{tid}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/soc-loop")
    ap.add_argument("--daemon-url", default="http://127.0.0.1:9014")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    env = os.environ.copy()
    env["SOC_LOOP_URL"] = a.daemon_url
    cli_path = Path(a.cli)
    cli_cmd = [sys.executable, "-B", str(cli_path)] if cli_path.suffix == ".py" else [str(cli_path)]

    run_cli(cli_cmd, env, "shift-info")
    pods_resp = run_cli(cli_cmd, env, "pods")
    pods = {
        p["pod_id"]: {"cap": int(p["analyst_capacity"]), "alerts": int(p["active_alerts"])}
        for p in pods_resp["pods"]
    }

    _hop_stage = [1]
    while True:
        q = run_cli(cli_cmd, env, "fp-queue")
        bulletins = q["bulletins"]
        for b in bulletins:
            fid = b["fp_id"]
            src = b["source_pod"]
            cnt = int(b["dismissed_alerts"])
            run_cli(cli_cmd, env, "dismiss-fp", "--fp", fid)
            pods[src]["alerts"] -= cnt

        for b in bulletins:
            fid = b["fp_id"]
            src = b["source_pod"]
            cnt = int(b["dismissed_alerts"])
            overloaded = [
                (v["alerts"] - v["cap"], pid)
                for pid, v in pods.items()
                if v["alerts"] > v["cap"]
            ]
            overloaded.sort(key=lambda x: (-x[0], x[1]))
            dst = overloaded[0][1]
            run_cli(
                cli_cmd,
                env,
                "reassign-capacity",
                "--fp",
                fid,
                "--from-pod",
                src,
                "--to-pod",
                dst,
                "--slots",
                str(cnt),
            )
            pods[src]["cap"] -= cnt
            pods[dst]["cap"] += cnt

        _hop_drain_tickets(a.daemon_url, _hop_stage[0])
        adv = run_cli(cli_cmd, env, "advance")
        _hop_stage[0] += 1
        if adv.get("converged") is True:
            break

    ver = run_cli(cli_cmd, env, "verify-queue")
    assert ver.get("ready_to_close") is True
    _hop_drain_tickets(a.daemon_url, 3)
    closed = run_cli(cli_cmd, env, "close-shift")

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "soc_triage_convergence.json").write_text(
        json.dumps(closed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
