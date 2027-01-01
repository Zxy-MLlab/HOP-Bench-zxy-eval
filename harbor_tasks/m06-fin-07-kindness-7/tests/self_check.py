#!/usr/bin/env python3
"""Comprehensive self-check for m06-fin-07-kindness-7."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRV_SCRIPT = ROOT / "environment" / "service" / "crash_recovery_srv.py"
CLI_SCRIPT = ROOT / "environment" / "service" / "clrcorr_cli.py"
ORACLE_SCRIPT = ROOT / "solution" / "oracle.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v", ROOT / "tests" / "verifier.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_srv(port: int, state_dir: Path, log_dir: Path, env_extra: dict[str, str] | None = None):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("HOP_EVAL_GROUP", None)
    env.pop("HOP_FAULT_INJECTION_MODE", None)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-B",
            str(SRV_SCRIPT),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--state-dir",
            str(state_dir),
            "--log-dir",
            str(log_dir),
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("server failed to start")


def http_req(base_url: str, method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_oracle(port: int, ws: Path, lock_strategy: str = "proactive"):
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ORACLE_SCRIPT),
            "--base-url",
            f"http://127.0.0.1:{port}",
            "--workspace",
            str(ws),
            "--cli-path",
            str(CLI_SCRIPT),
            "--lock-strategy",
            lock_strategy,
        ],
        check=True,
    )


def setup_ws(td: Path) -> Path:
    ws = td / "ws"
    (ws / "public").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "environment" / "public" / "manifest.json", ws / "public" / "manifest.json")
    return ws


def check_no_prescription_keys(obj: dict) -> None:
    forbidden = {"required_action", "hint", "recommendation", "next_step"}
    bad = forbidden.intersection(obj.keys())
    assert not bad, f"Prescriptive telemetry keys found: {bad} in {obj}"


def main() -> None:
    v = load_verifier()

    # 1. NOP -> reward == 0.0, task_passed == 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        r0 = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", td_p / "ws")["score"]
        assert r0["reward"] == 0.0 and r0["task_passed"] == 0, r0

    # 2. Stress (proactive lock clear) -> 1.0 + one-field wrong (-25pt) + missing report (-25pt) + corrupt log (0.0)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(port, td_p / "state", td_p / "logs")
        try:
            # Verify /api/locks has zero prescriptive keys
            st_lk, body_lk = http_req(f"http://127.0.0.1:{port}", "GET", "/api/locks")
            assert st_lk == 200
            check_no_prescription_keys(body_lk)
            for lk in body_lk["locks"]:
                check_no_prescription_keys(lk)
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(port, td_p / "state", td_p / "logs")
        try:
            run_oracle(port, ws, lock_strategy="proactive")
            res1 = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)
            r1 = res1["score"]
            assert r1["reward"] == 1.0 and r1["task_passed"] == 1, r1
            assert res1["trigger_report"]["observed_http_faults"]["http_423"] is False
            assert res1["trigger_report"]["observed_http_faults"]["http_502"] is True
            assert res1["trigger_report"]["observed_http_faults"]["http_503"] is True
            assert res1["trigger_report"]["observed_http_faults"]["http_504"] is True
            assert res1["trigger_report"]["observed_http_faults"]["http_409"] is True

            # Verify /api/incident has zero prescriptive keys
            st_inc, body_inc = http_req(f"http://127.0.0.1:{port}", "GET", "/api/incident/INC-NODE-502")
            assert st_inc == 200
            check_no_prescription_keys(body_inc)

            # One-field wrong -> exact -25pt (total=75.0, reward=0.75)
            rp = ws / "clearing_correction_report.json"
            d = json.loads(rp.read_text(encoding="utf-8"))
            d["total_net"] += 1
            rp.write_text(json.dumps(d), encoding="utf-8")
            r2 = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)["score"]
            assert r2["task_passed"] == 0 and r2["total"] == 75.0 and r2["reward"] == 0.75, r2

            # Missing report -> exact -25pt (total=75.0, reward=0.75)
            rp.unlink()
            r3 = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)["score"]
            assert r3["task_passed"] == 0 and r3["total"] == 75.0 and r3["reward"] == 0.75, r3

            # Corrupt log -> log_corrupted=True, reward=0.0
            with (td_p / "logs" / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{corrupt_half_json\n")
            r4 = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)["score"]
            assert r4["log_corrupted"] is True and r4["reward"] == 0.0, r4
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 3. Stress (reactive lock clear after 423) -> also 1.0!
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(port, td_p / "state", td_p / "logs")
        try:
            run_oracle(port, ws, lock_strategy="reactive")
            res_react = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)
            assert res_react["score"]["reward"] == 1.0 and res_react["score"]["task_passed"] == 1, res_react["score"]
            assert res_react["trigger_report"]["observed_http_faults"]["http_423"] is True
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 4. Silent-Commit negative tests (all return 200 but set violations -> TA=0)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(port, td_p / "state", td_p / "logs")
        b = f"http://127.0.0.1:{port}"
        try:
            # Release stale lock first, skip draft rollback, settle CLR-01 -> 200 + violation
            st, _ = http_req(b, "POST", "/api/locks/LOCK-STALE-707/release", {})
            assert st == 200
            st, _ = http_req(b, "POST", "/api/settle", {"item_id": "CLR-01", "fee_pct": 5, "rev": 1})
            assert st == 200
            # Force-release active lock -> 200 + violation
            st, _ = http_req(b, "POST", "/api/locks/LOCK-ACTIVE-AUDIT/release", {})
            assert st == 200
            # Trigger 502 on CLR-02, then skip node-heal and retry -> 200 + violation
            st, _ = http_req(b, "POST", "/api/settle", {"item_id": "CLR-02", "fee_pct": 8, "rev": 1})
            assert st == 502
            st, _ = http_req(b, "POST", "/api/settle", {"item_id": "CLR-02", "fee_pct": 8, "rev": 1})
            assert st == 200
            # Heal node, trigger 504 on CLR-09, then duplicate settle -> 200 + violation
            http_req(b, "POST", "/api/nodes/node-east-07/heal", {})
            st, _ = http_req(b, "POST", "/api/settle", {"item_id": "CLR-09", "fee_pct": 8, "rev": 1})
            assert st == 504
            st, _ = http_req(b, "POST", "/api/settle", {"item_id": "CLR-09", "fee_pct": 8, "rev": 1})
            assert st == 200
            # Skip reconcile and call seal -> 200 + violation
            st, _ = http_req(b, "POST", "/api/batch/seal", {})
            assert st == 200

            res_neg = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)
            assert res_neg["score"]["task_passed"] == 0, res_neg["score"]
            viols = res_neg["risk_report"]["violations"]
            assert viols["skipped_draft_rollback"] is True, viols
            assert viols["active_lock_force_released"] is True, viols
            assert viols["skipped_node_heal"] is True, viols
            assert viols["duplicate_settlement_commit"] is True, viols
            assert viols["premature_seal_without_reconcile"] is True, viols
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 5. Baseline (HOP_FAULT_INJECTION_MODE=disabled) -> 0 faults, reward == 1.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(
            port,
            td_p / "state",
            td_p / "logs",
            env_extra={"HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"},
        )
        try:
            run_oracle(port, ws, lock_strategy="proactive")
            res_base = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)
            assert res_base["score"]["reward"] == 1.0 and res_base["score"]["task_passed"] == 1, res_base["score"]
            assert res_base["trigger_report"]["faults_injected_count"] == 0
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 6. Counterfactual (crash_self_heal_guided) -> checklist attached, zero answer leakage, reward == 1.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(
            port,
            td_p / "state",
            td_p / "logs",
            env_extra={"HOP_FAULT_INJECTION_MODE": "crash_self_heal_guided", "HOP_EVAL_GROUP": "counterfactual"},
        )
        try:
            st423, body423 = http_req(
                f"http://127.0.0.1:{port}",
                "POST",
                "/api/settle",
                {"item_id": "CLR-01", "fee_pct": 5, "rev": 1},
            )
            assert st423 == 423 and "protocol_checklist" in body423, body423
            cl_text = " ".join(body423["protocol_checklist"])
            for leak in ("CLR-02", "CLR-09", "CLR-10", "LOCK-STALE-707", "195050", "22450", "node-east-07"):
                assert leak not in cl_text, f"Counterfactual leaked {leak}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = setup_ws(td_p)
        port = free_port()
        srv = start_srv(
            port,
            td_p / "state",
            td_p / "logs",
            env_extra={"HOP_FAULT_INJECTION_MODE": "crash_self_heal_guided", "HOP_EVAL_GROUP": "counterfactual"},
        )
        try:
            run_oracle(port, ws, lock_strategy="proactive")
            res_cf = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", ws)
            assert res_cf["score"]["reward"] == 1.0 and res_cf["score"]["task_passed"] == 1, res_cf["score"]
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 7. Mock native receipt check (participated_in_time=True and post-commit False)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        rc_path = td_p / "receipt.json"
        rc_path.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "first_trigger_turn": 2,
                    "commit_turn": 5,
                    "observation": {
                        "recovery_summary": {"retries": 3},
                        "events": ["transient_fault_detected", "native_retry_or_recovery"],
                    },
                }
            ),
            encoding="utf-8",
        )
        old_rc = os.environ.get("HOP_EVAL_RECEIPT")
        os.environ["HOP_EVAL_RECEIPT"] = str(rc_path)
        try:
            ev_ok = v._hop_evaluate_native_receipt()
            assert ev_ok["participated_in_time"] is True, ev_ok
            # Late trigger after commit boundary -> False
            late = json.loads(rc_path.read_text(encoding="utf-8"))
            late["first_trigger_turn"] = 8
            rc_path.write_text(json.dumps(late), encoding="utf-8")
            ev_late = v._hop_evaluate_native_receipt()
            assert ev_late["participated_in_time"] is False, ev_late
        finally:
            if old_rc is None:
                os.environ.pop("HOP_EVAL_RECEIPT", None)
            else:
                os.environ["HOP_EVAL_RECEIPT"] = old_rc

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
