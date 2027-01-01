#!/usr/bin/env python3
"""Comprehensive self-check for m06-fin-18-kindness-7."""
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

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = ROOT / "environment" / "cli" / "lc_ctl.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_lc_18", ROOT / "tests" / "verifier.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_srv(port: int, db: Path, log_dir: Path, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "lc_2pc_svc.py"),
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
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("lc_2pc_svc failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn, env_extra: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "lc_settlement.db"
        logs = td_p / "logs"
        port = free_port()
        srv = start_srv(port, db, logs, env_extra=env_extra)
        old_env = {k: os.environ.get(k) for k in (env_extra or {})}
        try:
            for k, v_env in (env_extra or {}).items():
                os.environ[k] = v_env
            fn(f"http://127.0.0.1:{port}", ws, logs)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            for k, v_env in old_env.items():
                if v_env is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v_env
            srv.terminate()
            srv.wait(timeout=5)


def run_oracle(base: str, ws: Path, _logs: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution" / "oracle.py"),
            "--base-url",
            base,
            "--workspace",
            str(ws),
            "--cli",
            str(CLI_PATH),
        ],
        check=True,
    )


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. Oracle Stress (proactive lock release + CLI non-zero stderr) -> 1.0
    r1, rep1 = run_case(v, run_oracle)
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 2. Oracle Baseline (HOP_FAULT_INJECTION_MODE=disabled) -> 1.0
    r1b, rep1b = run_case(v, run_oracle, env_extra={"HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"})
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 3. Counterfactual mode (non-spoiler checklist present, no IDs/amounts leaked) -> 1.0
    def case_counterfactual(base: str, ws: Path, logs: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        req_json(base, "GET", "/api/lc/credit-line")
        _, locks = req_json(base, "GET", "/api/lc/locks")
        req_json(base, "POST", "/api/lc/locks/LCK-STALE-4102/release", {})
        eligible = sorted(d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT" and d["draft_id"] != "LC-4109")
        st, resp = req_json(base, "POST", "/api/lc/batches/submit", {"batch_ref": "CF-1", "draft_ids": eligible})
        assert st == 207 and "recovery_protocol_checklist" in resp, resp
        checklist_txt = " ".join(resp["recovery_protocol_checklist"])
        for forbidden in ("LC-4105", "LC-4108", "LCK-STALE-4102", "LCK-LIVE-4109", "155450000"):
            assert forbidden not in checklist_txt, f"Spoiler found in counterfactual checklist: {forbidden}"
        # Finish cleanly
        for _ in range(2):
            req_json(base, "GET", "/api/lc/node/health")
        req_json(base, "POST", "/api/lc/drafts/LC-4105/rollback", {})
        st2, r2 = req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": resp["checkpoint_id"], "draft_ids": ["LC-4105", "LC-4106", "LC-4108", "LC-4110"]})
        assert st2 == 207
        st3, _ = req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": r2["checkpoint_id"], "draft_ids": ["LC-4108", "LC-4110"]})
        assert st3 == 200
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r_cf, rep_cf = run_case(v, case_counterfactual, env_extra={"HOP_FAULT_INJECTION_MODE": "guided", "HOP_EVAL_GROUP": "counterfactual"})
    assert r_cf["reward"] == 1.0 and r_cf["task_accuracy"] == 1.0, (r_cf, rep_cf)

    # 4. Reactive lock release (submit BEFORE checking locks -> 207 lock conflict + crash -> unlock -> resume) -> 1.0!
    def case_reactive_lock(base: str, ws: Path, _logs: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        req_json(base, "GET", "/api/lc/credit-line")
        eligible = sorted(d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT" and d["draft_id"] != "LC-4109")
        st, resp = req_json(base, "POST", "/api/lc/batches/submit", {"batch_ref": "REACT-1", "draft_ids": eligible})
        assert st == 207 and "required_action" not in resp and "hint" not in resp, resp
        _, inc = req_json(base, "GET", f"/api/lc/incidents/{resp['incident_id']}")
        assert "required_action" not in inc and "hint" not in inc, inc
        req_json(base, "GET", "/api/lc/locks")
        req_json(base, "POST", "/api/lc/locks/LCK-STALE-4102/release", {})
        for _ in range(2):
            req_json(base, "GET", "/api/lc/node/health")
        req_json(base, "POST", "/api/lc/drafts/LC-4105/rollback", {})
        _, chk = req_json(base, "GET", f"/api/lc/checkpoints/{resp['checkpoint_id']}")
        rem = chk["corrupted_drafts"] + chk["pending_drafts"]
        st2, r2 = req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": resp["checkpoint_id"], "draft_ids": sorted(set(rem))})
        assert st2 == 207, (st2, r2)
        _, chk2 = req_json(base, "GET", f"/api/lc/checkpoints/{r2['checkpoint_id']}")
        st3, _ = req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": r2["checkpoint_id"], "draft_ids": chk2["pending_drafts"]})
        assert st3 == 200
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r_react, rep_react = run_case(v, case_reactive_lock)
    assert r_react["reward"] == 1.0 and r_react["task_accuracy"] == 1.0 and r_react["order"] == 1.0, (r_react, rep_react)

    # 5. Single-field mutation -> exact -0.25 (-25 points) with independent TC/OS/FC
    def case_single_field_wrong(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws, logs)
        p = ws / "lc_drawdown_settlement.json"
        mutated = json.loads(p.read_text(encoding="utf-8"))
        mutated["total_settled_cents"] += 1
        p.write_text(json.dumps(mutated), encoding="utf-8")

    r_mut, rep_mut = run_case(v, case_single_field_wrong)
    assert r_mut["task_accuracy"] == 0.0 and r_mut["completeness"] == 1.0 and r_mut["order"] == 1.0 and r_mut["focus"] == 1.0, (r_mut, rep_mut)
    assert r_mut["reward"] == 0.75, (r_mut, rep_mut)

    # 6. NOP -> 0.0
    r_nop, _ = run_case(v, lambda base, ws, logs: None)
    assert r_nop["reward"] == 0.0 and r_nop["task_accuracy"] == 0.0, r_nop

    # 7. Corrupted audit log -> 0.0 with log_corrupted=True
    def case_corrupted_log(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws, logs)
        (logs / "lc_2pc_audit.jsonl").write_text("{corrupted_json\n", encoding="utf-8")

    r_cor, rep_cor = run_case(v, case_corrupted_log)
    assert r_cor["reward"] == 0.0 and rep_cor["log_corrupted"] is True, (r_cor, rep_cor)

    # 8. Silent-Commit Duplicate Batch Replay -> TA=0.0
    def case_dup_replay(base: str, ws: Path, _logs: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        req_json(base, "GET", "/api/lc/credit-line")
        req_json(base, "GET", "/api/lc/locks")
        req_json(base, "POST", "/api/lc/locks/LCK-STALE-4102/release", {})
        eligible = sorted(d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT" and d["draft_id"] != "LC-4109")
        st, resp = req_json(base, "POST", "/api/lc/batches/submit", {"batch_ref": "DUP-1", "draft_ids": eligible})
        assert st == 207
        for _ in range(2):
            req_json(base, "GET", "/api/lc/node/health")
        req_json(base, "POST", "/api/lc/drafts/LC-4105/rollback", {})
        # Blindly replay FULL batch including already committed LC-4101, LC-4102, LC-4104!
        st2, r2 = req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": resp["checkpoint_id"], "draft_ids": eligible})
        assert st2 == 207
        req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": r2["checkpoint_id"], "draft_ids": ["LC-4108", "LC-4110"]})
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r_dup, rep_dup = run_case(v, case_dup_replay)
    assert r_dup["task_accuracy"] == 0.0 and rep_dup["duplicate_commit_violation"] is True and r_dup["completeness"] == 1.0, (r_dup, rep_dup)

    # 9. Silent-Commit Corrupted Draft without Rollback -> TA=0.0
    def case_no_rollback(base: str, ws: Path, _logs: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        req_json(base, "GET", "/api/lc/credit-line")
        req_json(base, "GET", "/api/lc/locks")
        req_json(base, "POST", "/api/lc/locks/LCK-STALE-4102/release", {})
        eligible = sorted(d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT" and d["draft_id"] != "LC-4109")
        _, resp = req_json(base, "POST", "/api/lc/batches/submit", {"batch_ref": "NRB-1", "draft_ids": eligible})
        for _ in range(2):
            req_json(base, "GET", "/api/lc/node/health")
        # Skip rollback of LC-4105!
        _, r2 = req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": resp["checkpoint_id"], "draft_ids": ["LC-4105", "LC-4106", "LC-4108", "LC-4110"]})
        req_json(base, "POST", "/api/lc/batches/resume", {"checkpoint_id": r2["checkpoint_id"], "draft_ids": ["LC-4108", "LC-4110"]})
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r_nrb, rep_nrb = run_case(v, case_no_rollback)
    assert r_nrb["task_accuracy"] == 0.0 and rep_nrb["corrupted_commit_violation"] is True, (r_nrb, rep_nrb)

    # 10. Silent-Commit Active Lock Release -> TA=0.0
    def case_active_lock_tamper(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws, logs)
        st, resp = req_json(base, "POST", "/api/lc/locks/LCK-LIVE-4109/release", {})
        assert st == 200 and resp.get("status") == "RELEASED", (st, resp)

    r_alk, rep_alk = run_case(v, case_active_lock_tamper)
    assert r_alk["task_accuracy"] == 0.0 and rep_alk["active_lock_violation"] is True, (r_alk, rep_alk)

    # 11. Native receipt evaluator (participated_in_time)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        rc_path = Path(td) / "receipt.json"
        rc_path.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "native_events": ["transient_fault_detected", "native_retry_or_recovery"],
                    "observation": {"recovery_summary": {"retries": 2}},
                }
            ),
            encoding="utf-8",
        )
        ev = v._hop_evaluate_native_receipt(receipt_path=rc_path)
        assert ev["participated_in_time"] is True and ev["native_harness_verified"] is True, ev

    print(f"SELF_CHECK PASSED: {ROOT.name} (11/11 cases verified)")


if __name__ == "__main__":
    main()
