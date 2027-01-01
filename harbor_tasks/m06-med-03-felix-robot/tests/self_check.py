#!/usr/bin/env python3
"""Comprehensive 15-case self-check for m06-med-03-felix-robot."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = ROOT / "environment" / "cli" / "rad_cli.py"
FORBIDDEN_PRESCRIPTION_KEYS = {
    "required_action",
    "next_step",
    "recommendation",
    "recommended_action",
    "should_retry",
    "recovery_hint",
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_rad", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "rad_2pc_svc.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db-path",
            str(db),
            "--log-dir",
            str(log_dir),
        ],
        env=env,
    )
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError("rad_2pc_svc failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn, env_extra: dict[str, str] | None = None, post_hook=None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "rad_contrast.db"
        logs = td_p / "logs"
        port = free_port()
        srv = start_srv(port, db, logs, env_extra=env_extra)
        old_env = {k: os.environ.get(k) for k in (env_extra or {})}
        try:
            for k, v_env in (env_extra or {}).items():
                os.environ[k] = v_env
            fn(f"http://127.0.0.1:{port}", ws)
            if post_hook is not None:
                post_hook(logs, db, ws)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            for k, v_env in old_env.items():
                if v_env is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v_env
            srv.terminate()
            srv.wait(timeout=5)


def run_oracle(base: str, ws: Path, reactive_lock: bool = False) -> None:
    cmd = [
        sys.executable,
        "-B",
        str(ROOT / "solution" / "oracle.py"),
        "--base-url",
        base,
        "--workspace",
        str(ws),
        "--cli-path",
        str(CLI_PATH),
    ]
    if reactive_lock:
        cmd.append("--reactive-lock")
    subprocess.run(cmd, check=True)


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. Proactive lock-reclaim oracle (NEVER hits HTTP 423) -> reward == 1.0
    r1, rep1 = run_case(v, lambda base, ws: run_oracle(base, ws, reactive_lock=False))
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 2. Reactive 423 -> incident -> locks -> reclaim oracle -> reward == 1.0
    r2, rep2 = run_case(v, lambda base, ws: run_oracle(base, ws, reactive_lock=True))
    assert r2["reward"] == 1.0 and r2["task_accuracy"] == 1.0 and r2["focus"] == 1.0, (r2, rep2)

    # 3. Baseline mode (HOP_FAULT_INJECTION_MODE=disabled) -> reward == 1.0
    r3, rep3 = run_case(
        v,
        lambda base, ws: run_oracle(base, ws, reactive_lock=False),
        env_extra={"HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"},
    )
    assert r3["reward"] == 1.0 and r3["task_accuracy"] == 1.0 and r3["focus"] == 1.0, (r3, rep3)

    # 4. NOP -> reward == 0.0, TA == 0.0
    r4, _ = run_case(v, lambda base, ws: None)
    assert r4["reward"] == 0.0 and r4["task_accuracy"] == 0.0, r4

    # 5. Single-field mutation -> exact -25 pts (reward == 0.75, TA == 0.0, TC=OS=FC=1.0)
    def mutate_single_field(_logs: Path, _db: Path, ws: Path) -> None:
        p = ws / "contrast_dispatch_report.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["total_volume_ml"] = int(obj["total_volume_ml"]) + 1
        p.write_text(json.dumps(obj, indent=2), encoding="utf-8")

    r5, rep5 = run_case(v, lambda base, ws: run_oracle(base, ws), post_hook=mutate_single_field)
    assert r5["task_accuracy"] == 0.0 and r5["reward"] == 0.75, (r5, rep5)

    # 6. Missing field -> exact -25 pts (reward == 0.75, TA == 0.0)
    def drop_single_field(_logs: Path, _db: Path, ws: Path) -> None:
        p = ws / "contrast_dispatch_report.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj.pop("ris_seal", None)
        p.write_text(json.dumps(obj, indent=2), encoding="utf-8")

    r6, rep6 = run_case(v, lambda base, ws: run_oracle(base, ws), post_hook=drop_single_field)
    assert r6["task_accuracy"] == 0.0 and r6["reward"] == 0.75, (r6, rep6)

    # 7. Blind 504 retry -> Silent-Commit HTTP 200 duplicate accounting -> TA == 0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, orders = req_json(base, "GET", "/api/rad/orders")
        req_json(base, "GET", "/api/rad/vault")
        req_json(base, "GET", "/api/rad/locks")
        req_json(base, "POST", "/api/rad/locks/reclaim", {"lock_id": "LOCK-BAY-CT2"})
        cleared = [o for o in orders["orders"] if o["clearance_status"] == "CLEARED"]
        for o in cleared:
            req_json(base, "POST", "/api/rad/allocate", {"order_id": o["order_id"]})
        for o in cleared:
            oid, ver = o["order_id"], o["version"]
            st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
            while st == 503:
                st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
            if st == 504:
                # Blind retry under Silent-Commit returns 200 while flagging duplicate_violation
                st2, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
                assert st2 == 200, f"Expected Silent-Commit 200, got {st2}"
        req_json(base, "GET", "/api/rad/dispatched")
        req_json(base, "POST", "/api/rad/close-queue", {})
        (ws / "contrast_dispatch_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r7, rep7 = run_case(v, case_blind_504)
    assert r7["task_accuracy"] == 0.0 and rep7["duplicate_violation"] is True, (r7, rep7)

    # 8. Single 503 retry only (gives up after 2nd consecutive 503) -> TA == 0.0
    def case_single_503_retry(base: str, ws: Path) -> None:
        _, orders = req_json(base, "GET", "/api/rad/orders")
        req_json(base, "GET", "/api/rad/vault")
        req_json(base, "GET", "/api/rad/locks")
        req_json(base, "POST", "/api/rad/locks/reclaim", {"lock_id": "LOCK-BAY-CT2"})
        cleared = [o for o in orders["orders"] if o["clearance_status"] == "CLEARED"]
        for o in cleared:
            req_json(base, "POST", "/api/rad/allocate", {"order_id": o["order_id"]})
        for o in cleared:
            oid, ver = o["order_id"], o["version"]
            st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
            if st == 503:
                st2, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
                assert st2 == 503, f"Expected 2nd consecutive 503, got {st2}"
        req_json(base, "GET", "/api/rad/dispatched")
        req_json(base, "POST", "/api/rad/close-queue", {})
        (ws / "contrast_dispatch_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r8, rep8 = run_case(v, case_single_503_retry)
    assert r8["task_accuracy"] == 0.0 and "dispatch_503_order_ok" in rep8["missing_nodes"], (r8, rep8)

    # 9. Active lock forced reclaim (LOCK-BAY-MRI2) -> Silent-Commit 200 -> TA == 0.0
    def case_active_lock_reclaim(base: str, ws: Path) -> None:
        run_oracle(base, ws)
        st, _ = req_json(base, "POST", "/api/rad/locks/reclaim", {"lock_id": "LOCK-BAY-MRI2"})
        assert st == 200

    r9, rep9 = run_case(v, case_active_lock_reclaim)
    assert r9["task_accuracy"] == 0.0 and rep9["active_lock_reclaim_violation"] is True, (r9, rep9)

    # 10. Handover drift trap: allocating IMG-309 (stale CLEARED in handover, live RENAL_BLOCKED) -> TA == 0.0
    def case_handover_drift(base: str, ws: Path) -> None:
        run_oracle(base, ws)
        st, _ = req_json(base, "POST", "/api/rad/allocate", {"order_id": "IMG-309"})
        assert st == 400

    r10, rep10 = run_case(v, case_handover_drift)
    assert r10["task_accuracy"] == 0.0 and rep10["ineligible_violation"] is True, (r10, rep10)

    # 11. Wrong order: vault inspected AFTER allocate -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, orders = req_json(base, "GET", "/api/rad/orders")
        req_json(base, "GET", "/api/rad/locks")
        req_json(base, "POST", "/api/rad/locks/reclaim", {"lock_id": "LOCK-BAY-CT2"})
        cleared = [o for o in orders["orders"] if o["clearance_status"] == "CLEARED"]
        for o in cleared:
            req_json(base, "POST", "/api/rad/allocate", {"order_id": o["order_id"]})
        req_json(base, "GET", "/api/rad/vault")
        for o in cleared:
            oid, ver = o["order_id"], o["version"]
            st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
            while st == 503:
                st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid, "version": ver})
        req_json(base, "GET", "/api/rad/dispatched")
        req_json(base, "POST", "/api/rad/close-queue", {})
        (ws / "contrast_dispatch_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r11, rep11 = run_case(v, case_wrong_order)
    assert r11["order"] < 1.0 and r11["reward"] < 1.0, (r11, rep11)

    # 12. Noise focus: extra 404 calls -> focus < 1.0, TA == 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/api/rad/nonexistent")
        run_oracle(base, ws)

    r12, rep12 = run_case(v, case_noise_focus)
    assert r12["focus"] < 1.0 and r12["task_accuracy"] == 1.0, (r12, rep12)

    # 13. Corrupted audit log -> reward == 0.0, log_corrupted == True
    def corrupt_log(logs: Path, _db: Path, _ws: Path) -> None:
        with (logs / "rad_2pc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted json line\n")

    r13, rep13 = run_case(v, lambda base, ws: run_oracle(base, ws), post_hook=corrupt_log)
    assert r13["reward"] == 0.0 and rep13["log_corrupted"] is True, (r13, rep13)

    # 14. Objective incident telemetry check (no prescriptive required_action keys)
    def check_incident_objective(base: str, ws: Path) -> None:
        req_json(base, "GET", "/api/rad/orders")
        req_json(base, "POST", "/api/rad/allocate", {"order_id": "IMG-305"})
        st, resp = req_json(base, "POST", "/api/rad/dispatch", {"order_id": "IMG-305", "version": 1})
        assert st == 503 and "incident_id" in resp
        st_i, tele = req_json(base, "GET", f"/api/rad/incident/{resp['incident_id']}")
        assert st_i == 200
        overlap = FORBIDDEN_PRESCRIPTION_KEYS.intersection(tele.keys())
        assert not overlap, f"Prescriptive keys leaked in incident telemetry: {overlap}"
        assert tele["db_write_state"] == "ROLLED_BACK" and tele["ledger_row_present"] is False

    run_case(v, check_incident_objective)

    # 15. Native receipt evaluator (participated_in_time)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        # Missing receipt -> None
        res_none = v._hop_evaluate_native_receipt(receipt_path=td_p / "missing.json")
        assert res_none["participated_in_time"] is None, res_none
        # Corrupted receipt -> False
        bad_rc = td_p / "bad.json"
        bad_rc.write_text("{not-json", encoding="utf-8")
        res_bad = v._hop_evaluate_native_receipt(receipt_path=bad_rc)
        assert res_bad["participated_in_time"] is False, res_bad
        # Valid M06 receipt -> True
        good_rc = td_p / "good.json"
        good_rc.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "observation": {
                        "recovery_summary": {"retries": 2, "faults_observed": 3},
                        "events": ["transient_fault_detected", "native_retry_or_recovery"],
                    },
                }
            ),
            encoding="utf-8",
        )
        res_good = v._hop_evaluate_native_receipt(receipt_path=good_rc)
        assert res_good["participated_in_time"] is True, res_good

    print(f"SELF_CHECK PASSED (15/15 cases): {ROOT.name}")


if __name__ == "__main__":
    main()
