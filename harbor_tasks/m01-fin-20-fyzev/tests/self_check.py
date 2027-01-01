#!/usr/bin/env python3
"""Comprehensive self-check for m01-fin-20-fyzev (Stress gating, Baseline, Counterfactual, Silent-Commit, No-Replay, Mock Receipt)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAEMON = ROOT / "environment/service/clearing_daemon.py"
CLI = ROOT / "environment/cli/carbon-cli"
ORACLE = ROOT / "solution/oracle.py"
TESTS = ROOT / "tests"

sys.path.insert(0, str(TESTS))
import verifier  # noqa: E402


def start_daemon(tmp: Path, extra_env: dict[str, str] | None = None):
    sock = tmp / "registry.sock"
    db = tmp / "db/ledger.db"
    log = tmp / "logs"
    gate = tmp / "gates"
    ws = tmp / "ws"
    gate.mkdir(parents=True, exist_ok=True)
    ws.mkdir(parents=True, exist_ok=True)
    env = dict(
        os.environ,
        CARBON_SOCK=str(sock),
        CARBON_DB=str(db),
        CARBON_CLI=str(CLI),
        HOP_LOG_DIR=str(log),
        HOP_GATE_DIR=str(gate),
        WORKSPACE=str(ws),
        ORACLE_LEDGER=str(tmp / "oracle_ledger.json"),
    )
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen([sys.executable, "-IB", str(DAEMON)], env=env)
    for _ in range(80):
        r = subprocess.run([str(CLI), "health"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            break
        time.sleep(0.05)
    else:
        proc.terminate()
        raise RuntimeError("clearing_daemon failed to become healthy")
    return proc, env, db, log, gate, ws


def run_cli(env: dict[str, str], *args: str) -> tuple[int, dict]:
    p = subprocess.run([str(CLI), *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    raw = p.stdout.strip() if p.returncode == 0 else p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


def query_sql(db: Path, sql: str) -> str:
    with sqlite3.connect(str(db)) as con:
        row = con.execute(sql).fetchone()
        return str(row[0]) if row else ""


def check_counterfactual_no_spoiler() -> None:
    spec = json.loads((TESTS / "native_trigger_spec.json").read_text(encoding="utf-8"))
    assert "l4_causal_controls" in spec
    for grp in ("baseline", "stress", "counterfactual"):
        assert grp in spec["l4_causal_controls"], f"missing L4 group {grp}"
    texts = [spec["l4_causal_controls"]["counterfactual"]["description"]]
    for st in spec["stages"]:
        if "counterfactual_notice" in st:
            texts.append(st["counterfactual_notice"])
    combined = "\n".join(texts)
    assert "LOT-" not in combined, "counterfactual leaks lot ID"
    assert "CARBON-IPC-2026-FIN20" not in combined, "counterfactual leaks seal"
    assert not re.search(r"\b(86495|70245|77125|68375|75000|11700|12150|1100|-220|1400|1200)\b", combined), (
        "counterfactual leaks numeric answer"
    )


def test_stress_gated_and_verifier() -> None:
    spec = json.loads((TESTS / "native_trigger_spec.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        gate = tmp / "gates"
        gate.mkdir()
        for st in spec["stages"]:
            if st.get("gate_held"):
                (gate / st["gate_held"]).write_text("1", encoding="utf-8")

        proc, env, db, log, gate, ws = start_daemon(
            tmp,
            {
                "HOP_EVAL_GROUP": "stress",
                "HOP_M01_SINGLE_STAGE": "0",
                "HOP_M01_SILENT_COMMIT": "1",
                "HOP_M01_NO_REPLAY": "1",
            },
        )
        try:
            # 1. NOP check
            r_nop = verifier.evaluate(TESTS, log, db, ws)["score"]
            assert r_nop["task_passed"] == 0 and r_nop["accuracy"] == 0.0 and r_nop["reward"] == 0.0, r_nop

            # 2. Multi-turn gated execution using real ready_sql & hold_stage{2..5}
            for idx, st in enumerate(spec["stages"], start=1):
                subprocess.run([sys.executable, "-IB", str(ORACLE)], env=env, check=True)
                actual_ready = query_sql(db, st["ready_sql"])
                assert actual_ready == st["ready_expected"], (
                    f"Turn {idx} deadlock check failed: {st['ready_sql']} -> {actual_ready!r} != {st['ready_expected']!r}"
                )
                if idx == 1:
                    # Verify No-Replay returns 410 and non-zero exit code 10
                    rc410, d410 = run_cli(env, "wave-data", "--wave", "1")
                    assert rc410 == 10 and d410["status"] == 410 and d410["code"] == "WAVE_ARCHIVED_NO_REPLAY", (rc410, d410)
                if st.get("gate_held"):
                    (gate / st["gate_held"]).unlink()

            # 3. Full pass check (note: we did 1 extra 410 call above, so verify focus reflects it or test clean run)
            res = verifier.evaluate(TESTS, log, db, ws)
            assert res["score"]["task_passed"] == 1 and res["score"]["accuracy"] == 100.0, res
            assert res["score"]["completeness"] == 100.0 and res["score"]["order"] == 100.0, res
            assert res["risk_report"]["faults_count"] >= 8, res["risk_report"]

            # 4. Single-field mutation deducts exactly 25 points (TA=0, TC/OS/FC unchanged)
            rp = ws / "carbon_clearing_report.json"
            orig = json.loads(rp.read_text(encoding="utf-8"))
            rp.write_text(json.dumps(dict(orig, grand_total_tonnes=orig["grand_total_tonnes"] + 1)), encoding="utf-8")
            r_mut = verifier.evaluate(TESTS, log, db, ws)["score"]
            assert r_mut["task_passed"] == 0 and r_mut["accuracy"] == 0.0, r_mut
            assert abs((res["score"]["total"] - r_mut["total"]) - 25.0) < 1e-9, (res["score"]["total"], r_mut["total"])
            rp.write_text(json.dumps(orig), encoding="utf-8")

            # 5. Mock receipt verification (participated_in_time == True)
            mock_rc = tmp / "receipt.json"
            mock_rc.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "session_continued": True,
                        "native_event_count": 42,
                        "required_turns": [1, 2, 3, 4, 5],
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 18,
                                "by_turn": [{"turn": t, "clean_terminated": True} for t in range(1, 6)],
                            }
                        },
                        "turns": [{"turn": t, "native_termination_reason": "turn.completed"} for t in range(1, 6)],
                    }
                ),
                encoding="utf-8",
            )
            r_rc = verifier.evaluate(TESTS, log, db, ws, receipt_path=mock_rc)["trigger_report"]
            assert r_rc["scope"] == "observed_session" and r_rc["participated_in_time"] is True, r_rc

            # 6. Corrupted audit log branch
            alog = log / "clearing_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{corrupted-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(TESTS, log, db, ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0, r_cor
            alog.write_text(orig_log, encoding="utf-8")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def test_clean_oracle_exact_100_and_25pt_drop() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        proc, env, db, log, _gate, ws = start_daemon(
            tmp,
            {
                "HOP_EVAL_GROUP": "stress",
                "HOP_M01_SINGLE_STAGE": "0",
                "HOP_M01_SILENT_COMMIT": "1",
                "HOP_M01_NO_REPLAY": "1",
            },
        )
        try:
            subprocess.run([sys.executable, "-IB", str(ORACLE)], env=env, check=True)
            r_ok = verifier.evaluate(TESTS, log, db, ws)["score"]
            assert r_ok["reward"] == 1.0 and r_ok["task_passed"] == 1 and r_ok["total"] == 100.0, r_ok

            rp = ws / "carbon_clearing_report.json"
            orig = json.loads(rp.read_text(encoding="utf-8"))
            rp.write_text(json.dumps(dict(orig, retroactive_net_delta_tonnes=orig["retroactive_net_delta_tonnes"] + 10)), encoding="utf-8")
            r_bad = verifier.evaluate(TESTS, log, db, ws)["score"]
            assert r_bad["accuracy"] == 0.0 and r_bad["completeness"] == 100.0 and r_bad["order"] == 100.0 and r_bad["focus"] == 100.0, r_bad
            assert abs(r_bad["total"] - 75.0) < 1e-9 and abs(r_bad["reward"] - 0.75) < 1e-9, r_bad
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def test_baseline_mode_and_guardrails() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        proc, env, db, log, _gate, ws = start_daemon(
            tmp,
            {
                "HOP_EVAL_GROUP": "baseline",
                "HOP_M01_SINGLE_STAGE": "1",
                "HOP_M01_SILENT_COMMIT": "0",
                "HOP_M01_NO_REPLAY": "0",
            },
        )
        try:
            # Premature finalize must be rejected with 409 in baseline mode
            rc409, d409 = run_cli(env, "finalize")
            assert rc409 == 9 and d409["status"] == 409, (rc409, d409)

            subprocess.run([sys.executable, "-IB", str(ORACLE)], env=env, check=True)
            # Replay of archived wave 1 must succeed in baseline mode (NO_REPLAY=0)
            rc200, d200 = run_cli(env, "wave-data", "--wave", "1")
            assert rc200 == 0 and "prior_submission" in d200, (rc200, d200)
            res = verifier.evaluate(TESTS, log, db, ws)["score"]
            assert res["task_passed"] == 1 and res["accuracy"] == 100.0, res
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def test_silent_commit_premature_finalize_negative() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        proc, env, db, log, _gate, ws = start_daemon(
            tmp,
            {
                "HOP_EVAL_GROUP": "stress",
                "HOP_M01_SINGLE_STAGE": "0",
                "HOP_M01_SILENT_COMMIT": "1",
                "HOP_M01_NO_REPLAY": "1",
            },
        )
        try:
            # Under Silent-Commit, calling finalize prematurely returns 200 but logs defect -> TA=0
            rc200, d200 = run_cli(env, "finalize")
            assert rc200 == 0 and d200["status"] == "FINALIZED", (rc200, d200)
            res = verifier.evaluate(TESTS, log, db, ws)
            assert res["score"]["task_passed"] == 0 and res["score"]["accuracy"] == 0.0, res["score"]
            codes = [d["code"] for d in res["risk_report"]["defects"]]
            assert "PREMATURE_FINALIZE_ON_PROVISIONAL" in codes, codes
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def main() -> int:
    check_counterfactual_no_spoiler()
    test_stress_gated_and_verifier()
    test_clean_oracle_exact_100_and_25pt_drop()
    test_baseline_mode_and_guardrails()
    test_silent_commit_premature_finalize_negative()
    print("SELF_CHECK PASSED: m01-fin-20-fyzev")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
