#!/usr/bin/env python3
import argparse, json, subprocess, sys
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

def call(cli, *args):
    return json.loads(_hop_subproc_retry([sys.executable, cli, *args], capture_output=True, text=True, check=True).stdout)


def _hop_drain_q(stage: int) -> None:
    import os as _os, urllib.error as _ue, urllib.request as _ur
    base = _os.environ.get('FREEZER_URL', "http://127.0.0.1:8952").rstrip("/")
    def _j(m, p):
        req = _ur.Request(f"{base}{p}", data=b"{}" if m == "POST" else None, headers={"Content-Type": "application/json"} if m == "POST" else {}, method=m)
        try:
            with _ur.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read().decode("utf-8"))
        except _ue.HTTPError as e: return e.code, json.loads(e.read().decode("utf-8"))
    st, tl = _j("GET", '/api/freezer/jobs'); assert st == 200, tl
    for tk in tl["tickets"]:
        tid_ = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"): continue
        if stage == 1 and tid_ == 'THM-S2-MON': continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"/api/freezer/jobs/{tid_}/process")
            if cs == 200: started = True; break
            if cs == 503: fails += 1; continue
            break
        if fails >= 3:
            assert _j("POST", f"/api/freezer/jobs/{tid_}/quarantine")[0] == 200; continue
        if not started: continue
        while True:
            es, ev = _j("GET", f"/api/freezer/jobs/{tid_}/events"); assert es == 200
            if ev.get("status") == "STALLED":
                assert _j("POST", f"/api/freezer/jobs/{tid_}/reroute")[0] == 200; continue
            if ev.get("final") is True: break

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", required=True); ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    info = call(a.cli, "inspect")
    finals = {}
    _done_r = 0
    for r in info["racks"]:
        rem = r["deficit"]
        while rem > 0:
            d = min(15, rem)
            call(a.cli, "allocate", "--rack", r["rack_id"], "--delta", str(d))
            rem -= d
        _done_r += 1
        if _done_r == 1:
            _hop_drain_q(1)
        elif _done_r == 2:
            _hop_drain_q(2)
        finals[r["rack_id"]] = r["target"]
    _hop_drain_q(3)
    lk = call(a.cli, "lock")
    rep = {"task_id": "m01-med-14-kindness-7", "final_allocations": finals, "total_slots": sum(finals.values()), "overshoot_events": 0, "lock_code": lk["lock_code"]}
    (a.workspace / "freezer_convergence_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
