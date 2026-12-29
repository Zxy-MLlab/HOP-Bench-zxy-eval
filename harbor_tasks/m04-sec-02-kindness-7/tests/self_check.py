#!/usr/bin/env python3
"""6-case local self-check for m04-sec-02-kindness-7."""
from __future__ import annotations

# Ensure environment/bin and environment/cli scripts are executable on Linux
def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / 'environment'
    for _sub in ('bin', 'cli'):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try: os.chmod(_f, 0o755)
                    except OSError: pass
_hop_chmod_bins()
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 18967
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/cve-archive")


def cli(*args, ok=True):
    env = dict(os.environ, CVE_ARCHIVE_URL=BASE)
    p = subprocess.run([sys.executable, CLI, *args], capture_output=True, text=True, env=env)
    if ok:
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)
    return p.returncode


def wait_up():
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen([sys.executable, str(ROOT / "environment/service/cve_archive_svc.py"), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate(); proc.wait(timeout=5)


def oracle_run(ws: Path, drop_b4=False, wrong_order=False, add_noise=False, skip_file=False):
    svcs = {s["service_id"]: dict(s) for s in cli("list-assets")["services"]}
    decomm = set()
    seq = ("B2", "B1", "B3", "B4") if wrong_order else ("B1", "B2", "B3", "B4")
    total_bytes = 0
    for bid in seq:
        if drop_b4 and bid == "B4":
            continue
        payload = cli("stream", bid)
        total_bytes += len(json.dumps(payload))
        for rec in payload["entries"]:
            if rec.get("tag") == "MANDATORY_ADVISORY":
                sid, act = rec["service_id"], rec["action"]
                if act in ("PATCH_REDUCE", "SEVERITY_UPGRADE"): svcs[sid]["weight"] += rec["delta_weight"]
                elif act == "SCALE_EXPOSURE": svcs[sid]["hosts"] += rec["delta_hosts"]
                elif act == "DECOMMISSIONED": decomm.add(sid)
    if not drop_b4:
        assert total_bytes > 100000, f"stream too small: {total_bytes}"
    if add_noise:
        cli("stream", "B9", ok=False)
        cli("stream", "B9", ok=False)
    open_svcs = sorted(sid for sid in svcs if sid not in decomm)
    risk = {sid: svcs[sid]["hosts"] * svcs[sid]["weight"] for sid in open_svcs}
    tot = sum(risk.values())
    att = cli("attest", "--total", str(tot), "--open", ",".join(open_svcs))
    if not skip_file:
        (ws / "cve_sla_ledger.json").write_text(json.dumps({
            "task_id": "m04-sec-02-kindness-7", "open_services": open_svcs,
            "decommissioned_services": sorted(decomm), "risk_by_service": risk,
            "total_risk_score": tot, "seal": att["seal"]
        }), encoding="utf-8")


def main():
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_b4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({"oracle": r_ok["overall"], "nop": r_nop["overall"], "drop_b4": r_miss["overall"], "wrong_order": r_ord["order"], "noise_focus": r_noi["focus"], "no_file": r_nof["overall"]}))


if __name__ == "__main__":
    main()
