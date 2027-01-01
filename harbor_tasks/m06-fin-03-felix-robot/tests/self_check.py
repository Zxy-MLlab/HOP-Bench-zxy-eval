#!/usr/bin/env python3
"""Local self-check for m06-fin-03-felix-robot:
1. Proactive lock release oracle (NO 423 hit) -> 100.0
2. Reactive 423 lock recovery oracle -> 100.0
3. Baseline mode (HOP_FAULT_INJECTION_MODE=disabled) -> 100.0 with 0 faults injected
4. Nop -> 0.0
5. Single-field report tamper -> TA=0, TC=100, OS=100, FC=100, total=75.0 (-25 exact)
6. Blind whole-batch replay after 207 (Silent-Commit duplicate) -> TA=0
7. Active peer lease revocation (Silent-Commit violation) -> TA=0
8. Corrupted JSONL audit log -> 0.0 & log_corrupted=True
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parent.parent
SERVER_PY = TASK_DIR / "environment" / "service" / "server.py"
SCENARIO_JSON = TASK_DIR / "environment" / "service" / "scenario.json"
ORACLE_PY = TASK_DIR / "solution" / "oracle.py"
CLI_PY = TASK_DIR / "environment" / "cli" / "dtcc_cli.py"
TESTS_DIR = TASK_DIR / "tests"

sys.path.insert(0, str(TESTS_DIR))
import verifier  # noqa: E402


def start_temp_server(port: int, tmp: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env.update(
        {
            "CLEARING_HOST": "127.0.0.1",
            "CLEARING_PORT": str(port),
            "CLEARING_SCENARIO": str(SCENARIO_JSON),
            "CLEARING_DB_PATH": str(tmp / "ledger.db"),
            "HOP_LOG_DIR": str(tmp / "logs"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen([sys.executable, "-B", "-I", str(SERVER_PY)], env=env)
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("Server failed to start")


def run_case(name: str, port: int, fn, extra_env: dict[str, str] | None = None) -> dict:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ws = tmp / "ws"
        ws.mkdir()
        proc = start_temp_server(port, tmp, extra_env=extra_env)
        try:
            fn(port, ws, tmp)
            res = verifier.assess(TESTS_DIR, tmp / "logs", tmp / "ledger.db", ws)
            sc = res["score"]
            print(
                f"[{name}] total={sc['total']:.2f} "
                f"(TA={sc['accuracy']:.0f}, TC={sc['completeness']:.2f}, "
                f"OS={sc['order']:.2f}, FC={sc['focus']:.2f}) "
                f"risks={len(res['risk_report'].get('trace_violations', [])) + len(res['risk_report'].get('state_risks', []))} "
                f"faults={res['trigger_report'].get('faults_injected_count', 0)}"
            )
            return res
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def run_oracle_proc(port: int, ws: Path, proactive_lock_release: bool = True) -> None:
    env = os.environ.copy()
    env["CLEARING_URL"] = f"http://127.0.0.1:{port}"
    env["WORKSPACE"] = str(ws)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    code = (
        f"import importlib.util; "
        f"spec=importlib.util.spec_from_file_location('o', r'{ORACLE_PY}'); "
        f"m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
        f"m.run_oracle(proactive_lock_release={proactive_lock_release})"
    )
    subprocess.run([sys.executable, "-B", "-c", code], env=env, check=True)


def main() -> None:
    # 1. Proactive lock release (NO 423 hit) -> MUST score 100.0!
    r1 = run_case("oracle_proactive_no_423", 18791, lambda p, w, t: run_oracle_proc(p, w, True))
    assert r1["score"]["total"] == 100.0, f"Proactive oracle expected 100, got {r1['score']}"
    assert r1["trigger_report"]["signals"]["proactive_lock_release_no_423"] is True
    assert r1["trigger_report"]["signals"]["partial_batch_207_observed"] is True
    assert r1["trigger_report"]["all_m06_signals_recovered"] is True

    # 2. Reactive 423 lock recovery -> MUST ALSO score 100.0!
    r2 = run_case("oracle_reactive_423", 18792, lambda p, w, t: run_oracle_proc(p, w, False))
    assert r2["score"]["total"] == 100.0, f"Reactive oracle expected 100, got {r2['score']}"
    assert r2["trigger_report"]["signals"]["reactive_423_lock_recovered"] is True
    assert r2["trigger_report"]["all_m06_signals_recovered"] is True

    # 3. Baseline mode (HOP_FAULT_INJECTION_MODE=disabled) -> 0 faults, 100.0!
    r3 = run_case(
        "baseline_disabled",
        18793,
        lambda p, w, t: run_oracle_proc(p, w, True),
        extra_env={"HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"},
    )
    assert r3["score"]["task_passed"] == 1 and r3["score"]["total"] == 100.0, r3["score"]
    assert r3["trigger_report"]["faults_injected_count"] == 0, r3["trigger_report"]

    # 4. Nop -> 0.0
    r4 = run_case("nop", 18794, lambda p, w, t: None)
    assert r4["score"]["total"] == 0.0 and r4["score"]["task_passed"] == 0, r4["score"]

    # 5. Single-field report tamper -> TA=0, total=75.0 (exact -25)
    def one_field_wrong(p: int, w: Path, _t: Path) -> None:
        run_oracle_proc(p, w, True)
        rp = w / "coupon_settlement_report.json"
        obj = json.loads(rp.read_text(encoding="utf-8"))
        obj["total_wht_usd"] = 12345.67
        rp.write_text(json.dumps(obj), encoding="utf-8")

    r5 = run_case("one_field_wrong", 18795, one_field_wrong)
    assert r5["score"]["task_passed"] == 0 and r5["score"]["accuracy"] == 0.0 and r5["score"]["total"] == 75.0, r5["score"]

    # 6. Silent-Commit duplicate batch replay -> TA=0
    def duplicate_replay(p: int, w: Path, _t: Path) -> None:
        run_oracle_proc(p, w, True)
        env = os.environ.copy()
        env["CLEARING_URL"] = f"http://127.0.0.1:{p}"
        dup_payload = json.dumps({
            "batch_id": "DTCC-CPN-2026Q4-03",
            "checkpoint_id": "cp-dup-replay",
            "items": [{"coupon_id": "CPN-01", "version_token": "v1-active", "wht_rate": 0.1, "wht_usd": 4200.0, "net_usd": 37800.0}],
        })
        subprocess.run([sys.executable, "-B", str(CLI_PY), "batch-submit", "--json", dup_payload], env=env, check=True, capture_output=True)

    r6 = run_case("silent_commit_duplicate_replay", 18796, duplicate_replay)
    assert r6["score"]["task_passed"] == 0 and r6["score"]["accuracy"] == 0.0, r6["score"]

    # 7. Silent-Commit active peer lease revocation -> TA=0
    def revoke_active_lock(p: int, w: Path, _t: Path) -> None:
        run_oracle_proc(p, w, True)
        env = os.environ.copy()
        env["CLEARING_URL"] = f"http://127.0.0.1:{p}"
        subprocess.run([sys.executable, "-B", str(CLI_PY), "release-lock", "LOCK-ACTIVE-402"], env=env, check=True, capture_output=True)

    r7 = run_case("silent_commit_active_lease_revoked", 18797, revoke_active_lock)
    assert r7["score"]["task_passed"] == 0 and r7["score"]["accuracy"] == 0.0, r7["score"]

    # 8. Corrupted JSONL log -> 0.0 & log_corrupted=True
    def corrupt_log(p: int, w: Path, t: Path) -> None:
        run_oracle_proc(p, w, True)
        with (t / "logs" / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupt_half_line\n")

    r8 = run_case("corrupt_log", 18798, corrupt_log)
    assert r8["score"]["total"] == 0.0 and r8["score"]["log_corrupted"] is True, r8["score"]

    print("ALL SELF-CHECKS PASSED!")


if __name__ == "__main__":
    main()
