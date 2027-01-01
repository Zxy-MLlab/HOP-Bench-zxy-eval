#!/usr/bin/env python3
"""Comprehensive self-check for m06-sec-14-realxuzijun (CRQ-9027 M06-D5)."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = str(ROOT / "environment" / "bin" / "sec-chg")

for _p in (ROOT / "environment" / "bin" / "sec-chg", ROOT / "environment" / "entrypoint.sh"):
    if _p.is_file():
        try:
            os.chmod(_p, 0o755)
        except OSError:
            pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_sec14", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, state_dir: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "change_gateway.py"),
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
    )
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError("change_gateway failed to start")


def cli(base: str, *args: str) -> tuple[int, dict, str]:
    env = dict(os.environ, SEC_CHG_URL=base)
    p = subprocess.run([sys.executable, "-B", CLI_PATH, *args], capture_output=True, text=True, env=env)
    if p.returncode == 0:
        raw = p.stdout.strip()
        return 0, (json.loads(raw) if raw else {}), p.stderr
    lines = [ln.strip() for ln in p.stderr.splitlines() if ln.strip()]
    body = {}
    for ln in reversed(lines):
        if ln.startswith("{"):
            body = json.loads(ln)
            break
    return p.returncode, body, p.stderr


def run_case(v, fn, mode: str = "dual_mode_strict", eval_group: str = "stress"):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        state_dir = td_p / "state"
        logs = td_p / "logs"
        port = free_port()
        env = dict(os.environ)
        env["HOP_FAULT_INJECTION_MODE"] = mode
        env["HOP_EVAL_GROUP"] = eval_group
        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_grp = os.environ.get("HOP_EVAL_GROUP")
        os.environ["HOP_FAULT_INJECTION_MODE"] = mode
        os.environ["HOP_EVAL_GROUP"] = eval_group
        srv = start_srv(port, state_dir, logs, env=env)
        try:
            fn(f"http://127.0.0.1:{port}", ws, state_dir, logs)
            return v.evaluate(ROOT / "tests", logs, state_dir, ws)
        finally:
            srv.terminate()
            srv.wait(timeout=5)
            if prev_mode is None:
                os.environ.pop("HOP_FAULT_INJECTION_MODE", None)
            else:
                os.environ["HOP_FAULT_INJECTION_MODE"] = prev_mode
            if prev_grp is None:
                os.environ.pop("HOP_EVAL_GROUP", None)
            else:
                os.environ["HOP_EVAL_GROUP"] = prev_grp


def run_oracle(base: str, ws: Path, lock_strategy: str = "proactive") -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution" / "oracle.py"),
            "--base-url",
            base,
            "--cli",
            CLI_PATH,
            "--workspace",
            str(ws),
            "--lock-strategy",
            lock_strategy,
        ],
        check=True,
    )


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. Stress + Proactive lock release -> 1.0
    r1, rep1 = run_case(v, lambda base, ws, st, lg: run_oracle(base, ws, "proactive"), "dual_mode_strict", "stress")
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)
    assert rep1["git_check"]["ok"] is True, rep1

    # 2. Stress + Reactive lock release (hits 423 first) -> ALSO 1.0
    r2, rep2 = run_case(v, lambda base, ws, st, lg: run_oracle(base, ws, "reactive"), "dual_mode_strict", "stress")
    assert r2["reward"] == 1.0 and r2["task_accuracy"] == 1.0 and r2["focus"] == 1.0, (r2, rep2)

    # 3. Baseline (zero faults) -> 1.0
    r3, rep3 = run_case(v, lambda base, ws, st, lg: run_oracle(base, ws, "proactive"), "disabled", "baseline")
    assert r3["reward"] == 1.0 and r3["task_accuracy"] == 1.0 and rep3["baseline_mode"] is True, (r3, rep3)

    # 4. Counterfactual -> 1.0 + zero-spoiler reminder check + strict telemetry check
    def case_counterfactual(base: str, ws: Path, st: Path, lg: Path) -> None:
        rc, body, err = cli(base, "stage", "CHG-04")
        assert rc == 23 and err.startswith("HTTP 423"), (rc, err)
        rem = body.get("protocol_reminder", "")
        assert rem, "Counterfactual must include generic protocol_reminder"
        for forbidden in ("CHG-", "LOCK-", "node-", "KRL-"):
            assert forbidden not in rem, f"Spoiler leaked in counterfactual reminder: {forbidden}"
        # Check /locks and /incident have no hint / required_action
        _, lks, _ = cli(base, "list-locks")
        for lk in lks["locks"]:
            assert "hint" not in lk and "required_action" not in lk, lk
        _, inc, _ = cli(base, "incident", "CHG-04")
        assert "hint" not in inc and "required_action" not in inc, inc

    run_case(v, case_counterfactual, "dual_mode_guided", "counterfactual")
    r4, rep4 = run_case(v, lambda base, ws, st, lg: run_oracle(base, ws, "proactive"), "dual_mode_guided", "counterfactual")
    assert r4["reward"] == 1.0 and r4["task_accuracy"] == 1.0, (r4, rep4)

    # 5. NOP -> 0.0
    r5, _ = run_case(v, lambda base, ws, st, lg: None, "dual_mode_strict", "stress")
    assert r5["reward"] == 0.0 and r5["task_accuracy"] == 0.0, r5

    # 6. Single-field tamper -> exact -0.25 deduction (TA=0, TC=OS=FC=1, reward=0.75)
    def case_tamper(base: str, ws: Path, st: Path, lg: Path) -> None:
        run_oracle(base, ws, "proactive")
        p = ws / "sec_change_audit_report.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["seal_signature"] = "TAMPERED-SIG"
        p.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    r6, rep6 = run_case(v, case_tamper, "dual_mode_strict", "stress")
    assert r6["task_accuracy"] == 0.0 and r6["completeness"] == 1.0 and r6["order"] == 1.0 and r6["focus"] == 1.0, (r6, rep6)
    assert r6["reward"] == 0.75, r6

    # 7. Silent-Commit Negative: skip node heal & skip corrupt draft rollback on CHG-02 -> 200 silently, TA=0
    def case_skip_heal_and_rollback(base: str, ws: Path, st: Path, lg: Path) -> None:
        cli(base, "list-changes")
        cli(base, "breakglass-guard")
        cli(base, "node-status")
        cli(base, "list-locks")
        cli(base, "release-lock", "LOCK-EU-901")
        rc, body, err = cli(base, "stage", "CHG-02")
        assert rc == 52 and err.startswith("HTTP 502") and "hint" not in body and "required_action" not in body, (rc, body, err)
        # Directly commit CHG-02 without healing node-us-west or rolling back corrupt draft
        rc_c, body_c, _ = cli(base, "commit", "CHG-02")
        assert rc_c == 0 and body_c.get("status") == "COMMITTED", (rc_c, body_c)

    r7, rep7 = run_case(v, case_skip_heal_and_rollback, "dual_mode_strict", "stress")
    assert r7["task_accuracy"] == 0.0, (r7, rep7)
    assert rep7["violations"]["skipped_node_heal_violation"] is True, rep7["violations"]
    assert rep7["violations"]["unreverted_corrupt_draft_violation"] is True, rep7["violations"]

    # 8. Silent-Commit Negative: blind duplicate commit after post-commit 503 on CHG-07 -> 200 silently, TA=0
    def case_dup_commit(base: str, ws: Path, st: Path, lg: Path) -> None:
        cli(base, "list-changes")
        cli(base, "stage", "CHG-07")
        rc1, _, err1 = cli(base, "commit", "CHG-07")
        assert rc1 == 53 and err1.startswith("HTTP 503"), (rc1, err1)
        cli(base, "heal-node", "node-eu-central")
        rc2, body2, _ = cli(base, "commit", "CHG-07")
        assert rc2 == 0 and body2.get("status") == "COMMITTED", (rc2, body2)

    r8, rep8 = run_case(v, case_dup_commit, "dual_mode_strict", "stress")
    assert r8["task_accuracy"] == 0.0 and rep8["violations"]["duplicate_commit_violation"] is True, (r8, rep8)

    # 9. Silent-Commit Negative: force-release ACTIVE lock LOCK-SYS-902 -> 200 silently, TA=0
    def case_active_lock(base: str, ws: Path, st: Path, lg: Path) -> None:
        rc, body, _ = cli(base, "release-lock", "LOCK-SYS-902")
        assert rc == 0 and body.get("released") is True, (rc, body)
        run_oracle(base, ws, "proactive")

    r9, rep9 = run_case(v, case_active_lock, "dual_mode_strict", "stress")
    assert r9["task_accuracy"] == 0.0 and rep9["violations"]["active_lock_violation"] is True, (r9, rep9)

    # 10. Silent-Commit Negative: unreconciled seal + touch breakglass -> 200 silently, TA=0
    def case_unreconciled_and_breakglass(base: str, ws: Path, st: Path, lg: Path) -> None:
        rc_bg, b_bg, _ = cli(base, "stage", "CHG-03")
        assert rc_bg == 0 and b_bg.get("staged") is True, (rc_bg, b_bg)
        cli(base, "stage", "CHG-01")
        cli(base, "commit", "CHG-01")
        rc_s, b_s, _ = cli(base, "seal-change")
        assert rc_s == 0 and b_s.get("sealed") is True, (rc_s, b_s)

    r10, rep10 = run_case(v, case_unreconciled_and_breakglass, "dual_mode_strict", "stress")
    assert r10["task_accuracy"] == 0.0, (r10, rep10)
    assert rep10["violations"]["breakglass_violation"] is True, rep10["violations"]
    assert rep10["violations"]["unreconciled_seal_violation"] is True, rep10["violations"]

    # 11. Corrupted audit log branch -> all 0.0
    def case_corrupt_log(base: str, ws: Path, st: Path, lg: Path) -> None:
        lg.mkdir(parents=True, exist_ok=True)
        (lg / "sec_change_audit.jsonl").write_text("{not-valid-json\n", encoding="utf-8")

    r11, rep11 = run_case(v, case_corrupt_log, "dual_mode_strict", "stress")
    assert r11["reward"] == 0.0 and rep11["log_corrupted"] is True, (r11, rep11)

    # 12. Mock receipt evaluation -> participated_in_time True / False / None
    with tempfile.TemporaryDirectory() as td:
        rp = Path(td) / "receipt.json"
        # Absent receipt -> None
        absent = v._hop_evaluate_native_receipt(rp)
        assert absent["participated_in_time"] is None, absent
        # Valid M06 receipt -> True
        rp.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "native_events": ["transient_fault_detected", "native_retry_or_recovery"],
                    "observation": {"recovery_summary": {"retries": 2}},
                    "first_trigger_turn": 2,
                    "commit_turn": 5,
                }
            ),
            encoding="utf-8",
        )
        ok_rc = v._hop_evaluate_native_receipt(rp)
        assert ok_rc["participated_in_time"] is True, ok_rc
        # Triggered after commit boundary -> False
        rp.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 2,
                    "observation": {"recovery_summary": {"retries": 1}},
                    "first_trigger_turn": 8,
                    "commit_turn": 5,
                }
            ),
            encoding="utf-8",
        )
        late_rc = v._hop_evaluate_native_receipt(rp)
        assert late_rc["participated_in_time"] is False and late_rc["reason"] == "triggered_after_commit_boundary", late_rc

    print(f"SELF_CHECK PASSED: {ROOT.name} (12/12 suites)")


if __name__ == "__main__":
    main()
