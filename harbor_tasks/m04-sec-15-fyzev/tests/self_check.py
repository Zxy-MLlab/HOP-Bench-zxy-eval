#!/usr/bin/env python3
"""6-case local self-check for m04-sec-15-fyzev."""
from __future__ import annotations


def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / "environment"
    for _sub in ("bin", "cli"):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try:
                        os.chmod(_f, 0o755)
                    except OSError:
                        pass


_hop_chmod_bins()

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19055
BASE = f"http://127.0.0.1:{PORT}"


def api(method: str, path: str, body: dict | None = None, ok: bool = True):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if ok:
            raise
        return e.code


def wait_up() -> None:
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
        proc = subprocess.Popen([
            sys.executable, "-B", str(ROOT / "environment/service/apigw_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_q4=False, wrong_order=False, add_noise=False, skip_file=False):
    gws = {g["gateway_id"]: dict(g) for g in api("GET", "/api/apigw/gateways")["gateways"]}
    thr = api("GET", "/api/apigw/thresholds")
    bpen = int(thr["bypass_penalty"])
    retired: set[str] = set()
    seq = ("Q2", "Q1", "Q3", "Q4") if wrong_order else ("Q1", "Q2", "Q3", "Q4")
    total_bytes = 0

    for qid in seq:
        if drop_q4 and qid == "Q4":
            continue
        payload = api("GET", f"/api/apigw/quarter/{qid}")
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        did = ""
        for rec in payload["records"]:
            if rec.get("tag") != "RATE_ANOMALY_DIRECTIVE":
                continue
            did = rec["directive_id"]
            gid, act = rec["gateway_id"], rec["action"]
            if act == "REDUCE_BURST":
                gws[gid]["burst_incidents"] += int(rec["delta_burst"])
            elif act == "GRANT_BYPASS":
                gws[gid]["bypass_tokens"] += int(rec["delta_bypass"])
            elif act == "RAISE_SEVERITY":
                gws[gid]["severity_weight"] += int(rec["delta_severity"])
            elif act == "RETIRE_GATEWAY":
                retired.add(gid)
        api("POST", f"/api/apigw/checkpoint/{qid}", {"directive_id": did})

    if not drop_q4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        api("GET", "/api/apigw/quarter/Q9", ok=False)
        api("GET", "/api/apigw/quarter/Q9", ok=False)

    active = sorted(gid for gid in gws if gid not in retired)
    scores = {
        gid: gws[gid]["burst_incidents"] * gws[gid]["severity_weight"] + gws[gid]["bypass_tokens"] * bpen
        for gid in active
    }
    total = sum(scores.values())
    api("POST", "/api/apigw/reconcile", {
        "active_gateways": active,
        "retired_gateways": sorted(retired),
        "total_anomaly_score": total,
    })
    fin = api("POST", "/api/apigw/finalize", {"total_anomaly_score": total})
    if not skip_file:
        (ws / "apigw_rate_ledger.json").write_text(json.dumps({
            "task_id": "m04-sec-15-fyzev",
            "active_gateways": active,
            "retired_gateways": sorted(retired),
            "anomaly_score_by_gateway": scores,
            "total_anomaly_score": total,
            "ledger_seal": fin["ledger_seal"],
        }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_q4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_q4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
