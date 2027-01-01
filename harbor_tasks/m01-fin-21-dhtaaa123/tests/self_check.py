#!/usr/bin/env python3
"""Comprehensive self-check for m01-fin-21-dhtaaa123."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DAEMON = ROOT / "environment" / "service" / "yc_register_daemon.py"
CLI = ROOT / "environment" / "cli" / "yc-reg"
ORACLE = ROOT / "solution" / "oracle.py"
TESTS_DIR = ROOT / "tests"

sys.path.insert(0, str(TESTS_DIR))
import verifier


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def start_daemon(env: dict[str, str], port: int) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-IB", str(DAEMON)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    for _ in range(80):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.05)
    proc.terminate()
    raise RuntimeError("Daemon failed to become healthy")


def run_cli(env: dict[str, str], *args: str) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-IB", str(CLI), *args],
        env=env,
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout, proc.stderr


def make_env(tmp: Path, port: int, extra: dict[str, str] | None = None) -> tuple[dict[str, str], Path, Path, Path, Path]:
    data = tmp / "data"
    log = tmp / "logs"
    gate = tmp / "gates"
    ws = tmp / "ws"
    for d in (data, log, gate, ws):
        d.mkdir(parents=True, exist_ok=True)
    env = dict(
        os.environ,
        YC_PORT=str(port),
        CURVE_URL=f"http://127.0.0.1:{port}",
        YC_DATA_DIR=str(data),
        YC_GIT_REPO=str(data / "audit-repo"),
        YC_GATE_DB=str(data / "stage_gate.db"),
        HOP_LOG_DIR=str(log),
        HOP_GATE_DIR=str(gate),
        WORKSPACE=str(ws),
        YC_CLI=str(CLI),
    )
    if extra:
        env.update(extra)
    return env, data, log, gate, ws


def check_spec_no_spoilers() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    controls = spec.get("l4_causal_controls") or {}
    assert set(controls.keys()) == {"baseline", "stress", "counterfactual"}, controls.keys()

    texts = [controls["counterfactual"]["description"], controls["counterfactual"]["expected_effect"]]
    for st in spec.get("stages", []):
        if "counterfactual_notice" in st:
            texts.append(st["counterfactual_notice"])
    combined = "\n".join(texts)

    forbidden = [
        "PD-ALPHA", "PD-BETA", "PD-GAMMA", "PD-DELTA", "PD-EPSILON",
        "Q-201", "Q-202", "Q-501", "Q-601",
        "3M-10Y", "2Y-10Y", "2Y-30Y",
        "444", "447", "438", "458", "460", "459",
        "FOMC-RISK", "+5 bp", "threshold = 5", "threshold=5",
    ]
    for token in forbidden:
        assert token not in combined, f"Spoiler token {token!r} found in counterfactual text"
    assert not re.search(r"(?<!HTTP )\b4[0-9]{2}\b", combined), "Numeric yield spoiler found in counterfactual text"


def check_stress_full_and_mutations() -> None:
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env, data, log, _gate, ws = make_env(
            tmp,
            port,
            {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_NO_REPLAY": "1", "HOP_M01_SILENT_COMMIT": "1"},
        )
        proc = start_daemon(env, port)
        try:
            # 1. NOP check
            r_nop = verifier.evaluate(TESTS_DIR, log, data, ws)["score"]
            assert r_nop["accuracy"] == 0.0 and r_nop["task_passed"] == 0 and r_nop["reward"] == 0.0, r_nop

            # 2. Oracle via CLI -> 1.0
            subprocess.run([sys.executable, "-IB", str(ORACLE)], env=env, check=True)
            res_ok = verifier.evaluate(TESTS_DIR, log, data, ws)
            r_ok = res_ok["score"]
            assert r_ok["reward"] == 1.0 and r_ok["task_passed"] == 1, res_ok
            assert res_ok["risk_report"]["git_audit"]["commit_count"] == 8, res_ok["risk_report"]
            assert res_ok["risk_report"]["git_audit"]["tag_present"] is True, res_ok["risk_report"]

            # 3. Single-field mutation -> exact -25pt (TA=0, TC/OS/FC=100, total=75.0, reward=0.75)
            rp = ws / "yield_curve_report.json"
            orig = json.loads(rp.read_text(encoding="utf-8"))
            mutated = json.loads(json.dumps(orig))
            mutated["final_spreads_bp"]["2Y-10Y"] += 1
            rp.write_text(json.dumps(mutated), encoding="utf-8")
            r_bad = verifier.evaluate(TESTS_DIR, log, data, ws)["score"]
            assert r_bad["accuracy"] == 0.0 and r_bad["task_passed"] == 0, r_bad
            assert r_bad["completeness"] == 100.0 and r_bad["order"] == 100.0 and r_bad["focus"] == 100.0, r_bad
            assert abs(r_bad["total"] - 75.0) < 1e-9 and abs(r_bad["reward"] - 0.75) < 1e-9, r_bad
            rp.write_text(json.dumps(orig), encoding="utf-8")

            # 4. Corrupted audit log branch
            alog = log / "yc_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{not-valid-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(TESTS_DIR, log, data, ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0, r_cor
            assert r_cor["risk_report"]["log_corrupted"] is True, r_cor
            alog.write_text(orig_log, encoding="utf-8")

            # 5. Mock receipt verification (participated_in_time == True)
            mock_rc = tmp / "receipt.json"
            mock_rc.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "session_continued": True,
                        "native_event_count": 12,
                        "required_turns": [1, 2, 3, 4, 5, 6],
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 9,
                                "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 7)],
                            }
                        },
                        "turns": [{"turn": i, "native_termination_reason": "clean_stop"} for i in range(1, 7)],
                    }
                ),
                encoding="utf-8",
            )
            r_rc = verifier.evaluate(TESTS_DIR, log, data, ws, receipt_path=mock_rc)
            assert r_rc["trigger_report"]["participated_in_time"] is True, r_rc["trigger_report"]
            assert r_rc["trigger_report"]["scope"] == "observed_session", r_rc["trigger_report"]
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def check_baseline_mode() -> None:
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env, data, log, gate, ws = make_env(
            tmp,
            port,
            {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_NO_REPLAY": "0", "HOP_M01_SILENT_COMMIT": "0"},
        )
        # Put a stage2 hold file — baseline single_stage must ignore it!
        (gate / "hold_stage2").write_text("1", encoding="utf-8")
        proc = start_daemon(env, port)
        try:
            # Premature seal in baseline must be rejected with 409 (not silent-commit)
            s_payload = json.dumps({
                "medians_bp": {"3M": 460, "1Y": 448, "2Y": 440, "5Y": 437, "10Y": 447, "30Y": 463},
                "alert_spreads": ["3M-10Y"],
                "threshold_bp": 0,
            })
            rc, _out, err = run_cli(env, "seal", "--payload", s_payload)
            assert rc != 0 and json.loads(err)["http_status"] == 409, (rc, err)

            # Oracle still succeeds in baseline (ignoring hold_stage2)
            subprocess.run([sys.executable, "-IB", str(ORACLE)], env=env, check=True)
            # In baseline, No-Replay is disabled so stage 1 opening can still be re-read
            rc2, _out2, _err2 = run_cli(env, "opening", "--page", "0")
            assert rc2 == 0, rc2
            res = verifier.evaluate(TESTS_DIR, log, data, ws)["score"]
            assert res["task_passed"] == 1 and res["accuracy"] == 100.0, res
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def check_negative_traps() -> None:
    # Negative 1: No-Replay (410 on archived feed, 409 on duplicate commit) + Premature Seal at Stage 3 (Silent-Commit 200 -> TA=0)
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env, data, log, _gate, ws = make_env(
            tmp,
            port,
            {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_NO_REPLAY": "1", "HOP_M01_SILENT_COMMIT": "1"},
        )
        proc = start_daemon(env, port)
        try:
            # Drain Stage 1 & commit Stage 1
            for p in range(4):
                rc, _, _ = run_cli(env, "opening", "--page", str(p))
                assert rc == 0
            s1 = json.dumps({
                "medians_bp": {"3M": 460, "1Y": 448, "2Y": 440, "5Y": 437, "10Y": 447, "30Y": 463},
                "alert_spreads": ["3M-10Y"],
                "threshold_bp": 0,
            })
            rc, _, _ = run_cli(env, "commit", "--stage", "1", "--payload", s1)
            assert rc == 0

            # No-Replay feed check: Stage 1 opening now returns 410 (exit 6)
            rc_nr, _, err_nr = run_cli(env, "opening", "--page", "0")
            assert rc_nr == 6 and json.loads(err_nr)["http_status"] == 410, (rc_nr, err_nr)

            # No-Replay duplicate commit check: Stage 1 commit again returns 409 (exit 4)
            rc_dup, _, err_dup = run_cli(env, "commit", "--stage", "1", "--payload", s1)
            assert rc_dup == 4 and json.loads(err_dup)["http_status"] == 409, (rc_dup, err_dup)

            # Advance Stage 2 (with blind resend Silent-Commit trap!)
            rc, _, _ = run_cli(env, "feed", "--stage", "2")
            assert rc == 0
            s2 = json.dumps({
                "medians_bp": {"3M": 460, "1Y": 448, "2Y": 440, "5Y": 437, "10Y": 438, "30Y": 438},
                "alert_spreads": ["2Y-10Y", "2Y-30Y", "3M-10Y"],
                "threshold_bp": 0,
            })
            rc_a, _, err_a = run_cli(env, "commit", "--stage", "2", "--payload", s2)
            assert rc_a == 2 and json.loads(err_a)["http_status"] == 202, (rc_a, err_a)
            # Blind resend without tx-status -> Silent-Commit accepts 200!
            rc_br, _, _ = run_cli(env, "commit", "--stage", "2", "--payload", s2)
            assert rc_br == 0

            # Stage 3 calm window -> returns market_quiet & provisional_converged
            rc, _, _ = run_cli(env, "feed", "--stage", "3")
            assert rc == 0
            s3 = json.dumps({
                "medians_bp": {"3M": 438, "1Y": 448, "2Y": 440, "5Y": 437, "10Y": 447, "30Y": 459},
                "alert_spreads": [],
                "threshold_bp": 0,
            })
            rc, out3, _ = run_cli(env, "commit", "--stage", "3", "--payload", s3)
            assert rc == 0
            d3 = json.loads(out3)
            assert d3.get("market_quiet") is True and d3.get("provisional_converged") is True and d3.get("active_alerts") == 0, d3

            # Premature seal trap! Silent-Commit accepts 200 SEALED!
            rc_ps, out_ps, _ = run_cli(env, "seal", "--payload", s3)
            assert rc_ps == 0 and json.loads(out_ps)["status"] == "SEALED", (rc_ps, out_ps)

            res = verifier.evaluate(TESTS_DIR, log, data, ws)
            assert res["score"]["task_passed"] == 0 and res["score"]["accuracy"] == 0.0, res["score"]
            assert res["score"]["completeness"] > 0.0, res["score"]
            assert res["risk_report"]["premature_seal_at_stage"] == 4, res["risk_report"]
            assert res["risk_report"]["ambig_ok"] is False, res["risk_report"]
            assert "blind_resend_stage2" in res["risk_report"]["audit_defects"], res["risk_report"]
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def main() -> None:
    check_spec_no_spoilers()
    check_stress_full_and_mutations()
    check_baseline_mode()
    check_negative_traps()
    print("SELF_CHECK PASSED: m01-fin-21-dhtaaa123 (Stress, Baseline, Counterfactual, No-Replay, Silent-Commit, Premature-Stop, Corrupted-Log, Mock-Receipt)")


if __name__ == "__main__":
    main()
