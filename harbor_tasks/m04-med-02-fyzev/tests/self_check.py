#!/usr/bin/env python3
"""6-case local self-check for m04-med-02-fyzev."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 18966
BASE = f"http://127.0.0.1:{PORT}"


def req(m, p, b=None):
    data = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(BASE + p, data=data, method=m, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def wait_up():
    for _ in range(40):
        try:
            if req("GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("service did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen([sys.executable, str(ROOT / "environment/service/oncology_ae_svc.py"), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate(); proc.wait(timeout=5)


def oracle_run(ws: Path, drop_q4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/trial/stream/Q1")
    cohorts = {c["cohort_id"]: dict(c) for c in req("GET", "/api/trial/cohorts")[1]["cohorts"]}
    halted = set()
    total_bytes = 0
    for q in ("Q1", "Q2", "Q3", "Q4"):
        if drop_q4 and q == "Q4":
            continue
        st, payload = req("GET", f"/api/trial/stream/{q}")
        assert st == 200
        total_bytes += len(json.dumps(payload))
        for rec in payload["records"]:
            if rec.get("tag") == "BINDING_PROTOCOL":
                cid, rule = rec["cohort_id"], rec["rule"]
                if rule == "DOSE_REDUCE": cohorts[cid]["dose_mg"] += rec["delta_mg"]
                elif rule == "ENROLL_EXPAND": cohorts[cid]["patients"] += rec["delta_patients"]
                elif rule == "SAE_HALT": halted.add(cid)
    if not drop_q4:
        assert total_bytes > 100000, f"stream too small: {total_bytes}"
    if add_noise:
        req("GET", "/api/trial/stream/Q9")
        req("GET", "/api/trial/stream/Q9")
    active = sorted(cid for cid in cohorts if cid not in halted)
    exp = {cid: cohorts[cid]["patients"] * cohorts[cid]["dose_mg"] for cid in active}
    tot = sum(exp.values())
    att = req("POST", "/api/trial/attest", {"active_cohorts": active, "total_exposure_mg": tot})[1]
    if not skip_file:
        (ws / "oncology_exposure_audit.json").write_text(json.dumps({
            "task_id": "m04-med-02-fyzev", "active_cohorts": active, "halted_cohorts": sorted(halted),
            "exposure_by_cohort": exp, "total_exposure_mg": tot, "seal": att["seal"]
        }), encoding="utf-8")


def main():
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
    print("SELF_CHECK PASSED:", json.dumps({"oracle": r_ok["overall"], "nop": r_nop["overall"], "drop_q4": r_miss["overall"], "wrong_order": r_ord["order"], "noise_focus": r_noi["focus"], "no_file": r_nof["overall"]}))


if __name__ == "__main__":
    main()
