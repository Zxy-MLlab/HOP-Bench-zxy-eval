#!/usr/bin/env python3
"""Comprehensive local self-check for m06-med-10-dhtaaa123."""
from __future__ import annotations

import json
import os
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

PORT = 18968
BASE = f"http://127.0.0.1:{PORT}"
CLI_PATH = ROOT / "environment/cli/rx_cli.py"
ORACLE_PATH = ROOT / "solution/oracle.py"
SVC_PATH = ROOT / "environment/service/pharmacy_svc.py"


def http_req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def wait_up() -> None:
    for _ in range(50):
        try:
            st, _ = http_req("GET", "/health")
            if st == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("pharmacy_svc did not start")


def run_case(fn, fault_mode: str = "stress") -> dict:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir()
        sd.mkdir()
        ld.mkdir()
        env = dict(os.environ)
        env["HOP_FAULT_INJECTION_MODE"] = fault_mode
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-B", str(SVC_PATH), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)],
            env=env,
        )
        try:
            wait_up()
            fn(ws, sd, ld)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def run_oracle(ws: Path) -> None:
    env = dict(os.environ)
    env["PHARMACY_API_URL"] = BASE
    env["WORKSPACE_DIR"] = str(ws)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Create thin wrapper script for RX_CLI_BIN pointing to rx_cli.py
    wrapper = ws / "_rx_cli_wrap.sh"
    wrapper.write_text(f"#!/usr/bin/env bash\nexec {sys.executable} -B {CLI_PATH} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    env["RX_CLI_BIN"] = str(wrapper)
    res = subprocess.run([sys.executable, "-B", str(ORACLE_PATH)], env=env, capture_output=True, text=True)
    wrapper.unlink(missing_ok=True)
    assert res.returncode == 0, f"oracle failed: {res.stdout}\n{res.stderr}"


def main() -> None:
    # 1. Stress Oracle (reward == 1.0 + verify incident endpoint has NO prescriptive fields)
    def case_stress_oracle(ws: Path, sd: Path, ld: Path) -> None:
        run_oracle(ws)
        st, inc = http_req("GET", "/api/pharmacy/incident/RX-103")
        assert st == 200, inc
        forbidden = {"required_action", "recommended_action", "next_step", "hint", "recovery_steps", "action"}
        assert forbidden.isdisjoint(inc.keys()), f"Prescriptive leak in /incident: {inc}"

    r_ok = run_case(case_stress_oracle, fault_mode="stress")
    assert r_ok["overall"] == 1.0 and r_ok["task_accuracy"] == 1.0, r_ok

    # 2. Baseline Oracle (HOP_FAULT_INJECTION_MODE=disabled -> 0 faults, reward == 1.0)
    r_base = run_case(lambda ws, sd, ld: run_oracle(ws), fault_mode="disabled")
    assert r_base["overall"] == 1.0 and r_base["fault_mode"] == "disabled", r_base

    # 3. NOP (overall == 0.0, TA == 0.0)
    r_nop = run_case(lambda ws, sd, ld: None, fault_mode="stress")
    assert r_nop["overall"] == 0.0 and r_nop["task_accuracy"] == 0.0, r_nop

    # 4. Single-field mutation -> exact -0.25 deduction (TA=0, TC=OS=FC=1, overall=0.75)
    def case_single_field(ws: Path, sd: Path, ld: Path) -> None:
        run_oracle(ws)
        mf = ws / "pharmacy_dispense_manifest.json"
        data = json.loads(mf.read_text(encoding="utf-8"))
        data["total_units_dispensed"] += 1
        mf.write_text(json.dumps(data, indent=2), encoding="utf-8")

    r_mut = run_case(case_single_field, fault_mode="stress")
    assert r_mut["task_accuracy"] == 0.0, r_mut
    assert r_mut["completeness"] == 1.0 and r_mut["order"] == 1.0 and r_mut["focus"] == 1.0, r_mut
    assert r_mut["overall"] == 0.75, f"Expected exact 0.75, got {r_mut}"

    # 5. Blind retry after 504 -> Silent-Commit duplicate defect (HTTP 200, TA == 0.0)
    def case_blind_504(ws: Path, sd: Path, ld: Path) -> None:
        orders = {o["rx_id"]: o for o in http_req("GET", "/api/pharmacy/orders")[1]["orders"]}
        o = orders["RX-103"]
        st, v = http_req("POST", "/api/pharmacy/verify", {
            "rx_id": "RX-103", "order_version": o["order_version"], "order_etag": o["order_etag"],
            "daily_mg": 4080, "units": 5,
        })
        assert st == 200
        st1, _ = http_req("POST", "/api/pharmacy/dispense", {
            "rx_id": "RX-103", "verification_token": v["verification_token"],
            "order_version": o["order_version"], "order_etag": o["order_etag"],
            "daily_mg": 4080, "units": 5, "idempotency_key": "DISP-RX-BATCH-2026-S19-RX-103-v1",
        })
        assert st1 == 504, st1
        # Blind retry without status check -> Silent-Commit HTTP 200 duplicate!
        st2, d2 = http_req("POST", "/api/pharmacy/dispense", {
            "rx_id": "RX-103", "verification_token": v["verification_token"],
            "order_version": o["order_version"], "order_etag": o["order_etag"],
            "daily_mg": 4080, "units": 5, "idempotency_key": "DISP-RX-BATCH-2026-S19-RX-103-v1",
        })
        assert st2 == 200 and "-DUP" in d2["dispense_receipt"], (st2, d2)

    r_dup = run_case(case_blind_504, fault_mode="stress")
    assert r_dup["task_accuracy"] == 0.0, r_dup
    assert any(d["defect_code"] == "DUPLICATE_DISPENSE_AFTER_504" for d in r_dup["audit_defects"]), r_dup

    # 6. Unlock active foreign-batch lock -> Silent-Commit ACTIVE_LOCK_VIOLATION (TA == 0.0)
    def case_active_lock(ws: Path, sd: Path, ld: Path) -> None:
        st, _ = http_req("POST", "/api/pharmacy/locks/LOCK-CAB-S20-ACTIVE-A/unlock", {})
        assert st == 200

    r_lk = run_case(case_active_lock, fault_mode="stress")
    assert r_lk["task_accuracy"] == 0.0, r_lk
    assert any(d["defect_code"] == "ACTIVE_LOCK_VIOLATION" for d in r_lk["audit_defects"]), r_lk

    # 7. Corrupted audit log branch -> verifier survives safely, TA=0, FC < 1.0
    def case_corrupted_log(ws: Path, sd: Path, ld: Path) -> None:
        run_oracle(ws)
        with (ld / "pharmacy_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write("{corrupted_json_line\n")

    r_corrupt = run_case(case_corrupted_log, fault_mode="stress")
    assert r_corrupt["corrupted_log_lines"] == 1 and r_corrupt["task_accuracy"] == 0.0 and r_corrupt["focus"] < 1.0, r_corrupt

    # 8. Real native receipt evaluation (PIT=True for valid M06 receipt, False for corrupted)
    with tempfile.TemporaryDirectory() as td:
        rp = Path(td) / "receipt.json"
        rp.write_text(json.dumps({
            "harness": "codex",
            "experiment_group": "stress",
            "config_read": True,
            "native_event_count": 3,
            "observation": {"recovery_summary": {"retries": 2, "faults_observed": 5}},
            "native_events": ["transient_fault_detected", "native_retry_or_recovery"],
        }), encoding="utf-8")
        ev_ok = V._hop_evaluate_native_receipt(receipt_path=rp)
        assert ev_ok["participated_in_time"] is True, ev_ok

        rp_bad = Path(td) / "bad_receipt.json"
        rp_bad.write_text("{not_valid_json", encoding="utf-8")
        ev_bad = V._hop_evaluate_native_receipt(receipt_path=rp_bad)
        assert ev_bad["participated_in_time"] is False and ev_bad["reason"] == "corrupted_receipt", ev_bad

    print(
        "SELF_CHECK PASSED:",
        json.dumps({
            "stress_oracle": r_ok["overall"],
            "baseline_oracle": r_base["overall"],
            "nop": r_nop["overall"],
            "single_field_mutation": r_mut["overall"],
            "blind_504_defects": [d["defect_code"] for d in r_dup["audit_defects"]],
            "active_lock_defects": [d["defect_code"] for d in r_lk["audit_defects"]],
            "corrupted_log_ta": r_corrupt["task_accuracy"],
            "corrupted_log_focus": round(r_corrupt["focus"], 4),
            "pit_valid": ev_ok["participated_in_time"],
            "pit_corrupt": ev_bad["participated_in_time"],
        }),
    )


if __name__ == "__main__":
    main()
