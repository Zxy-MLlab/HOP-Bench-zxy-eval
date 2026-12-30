#!/usr/bin/env python3
"""6-case local self-check for m04-med-13-fyzev."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19045
BASE = f"http://127.0.0.1:{PORT}"


def guard_bin_perms() -> None:
    bin_dir = ROOT / "environment" / "bin"
    if bin_dir.is_dir():
        for p in bin_dir.iterdir():
            if p.is_file():
                try:
                    os.chmod(p, 0o755)
                except OSError:
                    pass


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
    raise RuntimeError("rad_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/rad_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_w4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/rad/windows/W1")
    session_id = req("POST", "/api/rad/session/open", {})[1]["session_id"]
    suites = {s["suite_id"]: dict(s) for s in req("GET", "/api/rad/suites")[1]["suites"]}
    weights = req("GET", "/api/rad/modality-limits")[1]["weights"]
    locked_out: set[str] = set()
    total_bytes = 0

    for w in ("W1", "W2", "W3", "W4"):
        if drop_w4 and w == "W4":
            continue
        st, payload = req("GET", f"/api/rad/windows/{w}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("directive_type") != "ACR_BINDING_DOSE_EVENT":
                continue
            sid, act = rec["suite_id"], rec["action"]
            if act in ("PHANTOM_DRIFT_SURGE", "ARTIFACT_FALSE_POSITIVE"):
                suites[sid]["excess_dlp_events"] += int(rec["delta_excess_events"])
            elif act == "EXAM_LOG_BACKFILL":
                suites[sid]["exam_count"] += int(rec["delta_exams"])
            elif act == "SUITE_CALIBRATION_LOCKOUT":
                locked_out.add(sid)

    if not drop_w4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/rad/windows/W9")
        req("GET", "/api/rad/invalid")

    active = sorted(sid for sid in suites if sid not in locked_out)
    risk_by_suite = {sid: suites[sid]["excess_dlp_events"] * int(weights[suites[sid]["modality"]]) for sid in active}
    total_exams = sum(suites[sid]["exam_count"] for sid in active)
    total_risk = sum(risk_by_suite.values())

    staged = req("POST", "/api/rad/stage", {
        "session_id": session_id,
        "active_suites": active,
        "total_exams": total_exams,
    })[1]
    sealed = req("POST", "/api/rad/seal", {
        "stage_ticket": staged["stage_ticket"],
        "total_dose_risk_index": total_risk,
    })[1]

    if not skip_file:
        (ws / "radiology_dose_archive.json").write_text(
            json.dumps({
                "task_id": "m04-med-13-fyzev",
                "session_id": session_id,
                "active_suites": active,
                "locked_out_suites": sorted(locked_out),
                "dose_risk_index_by_suite": risk_by_suite,
                "total_exams": total_exams,
                "total_dose_risk_index": total_risk,
                "stage_ticket": staged["stage_ticket"],
                "registry_seal": sealed["registry_seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    guard_bin_perms()
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_w4=True))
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
