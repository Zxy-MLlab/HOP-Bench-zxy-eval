#!/usr/bin/env python3
"""6-case local self-check for m04-med-11-lh."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19043
BASE = f"http://127.0.0.1:{PORT}"


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_up() -> None:
    for _ in range(50):
        try:
            if req("GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("ssi_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/ssi_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_c4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/ssi/cohorts/C1")
    window_id = req("POST", "/api/ssi/window/open", {})[1]["window_id"]
    depts = {d["dept_id"]: dict(d) for d in req("GET", "/api/ssi/departments")[1]["departments"]}
    weights = req("GET", "/api/ssi/risk-weights")[1]["weights"]
    suspended: set[str] = set()
    total_bytes = 0

    for c in ("C1", "C2", "C3", "C4"):
        if drop_c4 and c == "C4":
            continue
        st, payload = req("GET", f"/api/ssi/cohorts/{c}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("flag") != "NHSN_BINDING_ADJUDICATION":
                continue
            did, act = rec["dept_id"], rec["action"]
            if act in ("LATE_CULTURE_CONFIRMED", "DUPLICATE_CASE_RETRACT"):
                depts[did]["observed_ssi"] += int(rec["delta_ssi"])
            elif act == "CASE_VOLUME_REVISED":
                depts[did]["procedures"] += int(rec["delta_procedures"])
            elif act == "WARD_DIVERSION_SUSPEND":
                suspended.add(did)

    if not drop_c4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/ssi/cohorts/C9")
        req("GET", "/api/ssi/unknown")

    active = sorted(did for did in depts if did not in suspended)
    burden_by_dept = {did: depts[did]["observed_ssi"] * int(weights[depts[did]["risk_tier"]]) for did in active}
    total_procs = sum(depts[did]["procedures"] for did in active)
    total_burden = sum(burden_by_dept.values())

    staged = req("POST", "/api/ssi/stage", {
        "window_id": window_id,
        "active_departments": active,
        "total_procedures": total_procs,
    })[1]
    committed = req("POST", "/api/ssi/commit", {
        "stage_token": staged["stage_token"],
        "total_weighted_burden": total_burden,
    })[1]

    if not skip_file:
        (ws / "ssi_surveillance_ledger.json").write_text(
            json.dumps({
                "task_id": "m04-med-11-lh",
                "window_id": window_id,
                "active_departments": active,
                "suspended_departments": sorted(suspended),
                "weighted_burden_by_dept": burden_by_dept,
                "total_procedures": total_procs,
                "total_weighted_burden": total_burden,
                "stage_token": staged["stage_token"],
                "seal": committed["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_c4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_batch": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "skip_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
