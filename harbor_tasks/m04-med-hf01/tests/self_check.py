#!/usr/bin/env python3
"""6-case local self-check for m04-med-hf01."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19047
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
    raise RuntimeError("hf_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/hf_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_q4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/hf/quarters/Q2")
    ledger_id = req("POST", "/api/hf/ledger/open", {})[1]["ledger_id"]
    clinics = {c["clinic_id"]: dict(c) for c in req("GET", "/api/hf/clinics")[1]["clinics"]}
    mults = req("GET", "/api/hf/risk-multipliers")[1]["multipliers"]
    cap = int(req("GET", "/api/hf/benchmark-cap")[1]["clinic_penalty_cap"])
    deactivated: set[str] = set()
    total_bytes = 0

    for q in ("Q1", "Q2", "Q3", "Q4"):
        if drop_q4 and q == "Q4":
            continue
        st, payload = req("GET", f"/api/hf/quarters/{q}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("marker") != "HF_BINDING_RECONCILIATION":
                continue
            cid, act = rec["clinic_id"], rec["action"]
            if act in ("LATE_ED_READMISSION", "PLANNED_ABLATION_EXEMPT"):
                clinics[cid]["readmissions_30d"] += int(rec["delta_readmissions"])
            elif act == "DISCHARGE_CENSUS_AUDIT":
                clinics[cid]["discharges"] += int(rec["delta_discharges"])
            elif act == "CLINIC_MERGER_DEACTIVATE":
                deactivated.add(cid)

    if not drop_q4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/hf/quarters/Q9")
        req("GET", "/api/hf/missing")

    active = sorted(cid for cid in clinics if cid not in deactivated)
    capped_by_clinic = {
        cid: min(clinics[cid]["readmissions_30d"] * int(mults[clinics[cid]["nyha_focus"]]), cap)
        for cid in active
    }
    total_discharges = sum(clinics[cid]["discharges"] for cid in active)
    total_penalty = sum(capped_by_clinic.values())

    staged = req("POST", "/api/hf/stage", {
        "ledger_id": ledger_id,
        "active_clinics": active,
        "total_discharges": total_discharges,
    })[1]
    committed = req("POST", "/api/hf/commit", {
        "stage_key": staged["stage_key"],
        "total_capped_penalty": total_penalty,
    })[1]

    if not skip_file:
        (ws / "hf_readmission_ledger.json").write_text(
            json.dumps({
                "task_id": "m04-med-hf01",
                "ledger_id": ledger_id,
                "active_clinics": active,
                "deactivated_clinics": sorted(deactivated),
                "capped_penalty_by_clinic": capped_by_clinic,
                "total_discharges": total_discharges,
                "total_capped_penalty": total_penalty,
                "stage_key": staged["stage_key"],
                "ledger_seal": committed["ledger_seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    guard_bin_perms()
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
        "drop_batch": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "skip_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
