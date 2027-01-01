#!/usr/bin/env python3
"""Comprehensive local self-check for m01-med-14-kindness-7."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/cryo_rpc_daemon.py"
CLI = ROOT / "environment/service/freezer_sql.py"
INIT = ROOT / "environment/service/init_freezer_db.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"
SPEC = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))


def start_daemon(sock: Path, sd: Path, ld: Path, env: dict[str, str]) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, "-B", str(DAEMON), "--sock", str(sock), "--state-dir", str(sd), "--log-dir", str(ld)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(60):
        res = subprocess.run(
            [sys.executable, "-B", str(CLI), "--sock", str(sock), "health"],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            return proc
        time.sleep(0.05)
    proc.kill()
    err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    raise RuntimeError(f"Daemon failed to start: {err}")


def stop_daemon(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def run_cli(sock: Path, *args: str) -> tuple[int, dict]:
    p = subprocess.run(
        [sys.executable, "-B", str(CLI), "--sock", str(sock), *args],
        capture_output=True,
        text=True,
    )
    raw = (p.stdout if p.returncode == 0 else p.stderr).strip()
    return p.returncode, (json.loads(raw) if raw else {})


def run_verifier(ld: Path, sd: Path, ws: Path, out: Path, receipt: Path | None = None) -> tuple[dict, dict, dict]:
    cmd = [
        sys.executable,
        "-B",
        str(VERIFIER),
        "--hop-log-dir",
        str(ld),
        "--state-dir",
        str(sd),
        "--workspace",
        str(ws),
        "--tests-dir",
        str(TESTS_DIR),
        "--out-dir",
        str(out),
    ]
    if receipt is not None:
        cmd.extend(["--receipt-path", str(receipt)])
    subprocess.run(cmd, check=True)
    return (
        json.loads((out / "score.json").read_text(encoding="utf-8")),
        json.loads((out / "risk_report.json").read_text(encoding="utf-8")),
        json.loads((out / "trigger_report.json").read_text(encoding="utf-8")),
    )


def check_counterfactual_no_spoilers() -> None:
    forbidden = ["12300", "2355", "145", "CRYO-ONC", "CRYO-HEM", "CRYO-NEU", "CRYO-IMM", "CRYO-VAC", "BAT-W1", "BAT-W2", "BAT-W3", "CRYO-CONVERGE"]
    texts = [SPEC["l4_causal_controls"]["counterfactual"]["description"]]
    texts.extend(s.get("counterfactual_notice", "") for s in SPEC["stages"])
    blob = "\n".join(texts)
    for tok in forbidden:
        assert tok not in blob, f"Spoiler token {tok!r} leaked in counterfactual!"


def test_stress_with_real_gates(group: str = "stress") -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sd, ld, ws, out, gdir = tmp / "state", tmp / "log", tmp / "ws", tmp / "out", tmp / "gates"
        for d in (sd, ld, ws, gdir):
            d.mkdir()
        sock = tmp / "freezer.sock"
        subprocess.run([sys.executable, "-B", str(INIT), "--state-dir", str(sd), "--workspace", str(ws)], check=True)

        # Create real stage gate hold files
        for stg in SPEC["stages"]:
            if stg["gate_held"]:
                (gdir / stg["gate_held"]).write_text("1", encoding="utf-8")

        env = os.environ.copy()
        env.update(SPEC["l4_causal_controls"][group]["env_overrides"])
        env["HOP_GATE_DIR"] = str(gdir)
        proc = start_daemon(sock, sd, ld, env)
        try:
            for stg in SPEC["stages"]:
                subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(ORACLE),
                        "--cli",
                        str(CLI),
                        "--sock",
                        str(sock),
                        "--workspace",
                        str(ws),
                        "--stop-on-425",
                    ],
                    check=True,
                )
                # Verify ready_sql against SQLite DB (anti-deadlock check!)
                with sqlite3.connect(sd / "freezer.db") as conn:
                    val = str(conn.execute(stg["ready_sql"]).fetchone()[0])
                assert val == str(stg["ready_expected"]), f"Turn {stg['turn']} ready_sql mismatch: {val} != {stg['ready_expected']}"
                if stg["gate_held"]:
                    (gdir / stg["gate_held"]).unlink()

            # Mock valid host receipt
            receipt = tmp / "receipt.json"
            receipt.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": group,
                        "config_read": True,
                        "session_continued": True,
                        "native_event_count": 12,
                        "required_turns": [1, 2, 3, 4, 5],
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 18,
                                "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 6)],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            score, risk, trig = run_verifier(ld, sd, ws, out, receipt)
            assert score["reward"] == 1.0 and score["task_passed"] == 1, (group, score, risk)
            assert trig["participated_in_time"] is True, trig
            assert risk["violation_count"] == 0, risk

            # Single-field tamper -> exact -25pt deduction (75.0 / 0.75)
            rep_path = ws / "freezer_convergence_report.json"
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            rep["final_usd_spent"] = 99999
            rep_path.write_text(json.dumps(rep), encoding="utf-8")
            score_t, _, _ = run_verifier(ld, sd, ws, out / "tamper", receipt)
            assert score_t["task_passed"] == 0 and score_t["accuracy"] == 0.0, score_t
            assert score_t["completeness"] == 100.0 and score_t["order"] == 100.0 and score_t["focus"] == 100.0, score_t
            assert score_t["Mean4"] == 75.0 and score_t["reward"] == 0.75, score_t

            # Corrupted receipt branch
            bad_rc = tmp / "bad_receipt.json"
            bad_rc.write_text("{bad", encoding="utf-8")
            _, _, trig_bad = run_verifier(ld, sd, ws, out / "bad_rc", bad_rc)
            assert trig_bad["participated_in_time"] is False and trig_bad["scope"] == "corrupted_receipt", trig_bad

            # Corrupted audit log branch
            with (ld / "cli_audit.jsonl").open("a", encoding="utf-8") as fh:
                fh.write('{"broken_json":\n')
            score_c, _, _ = run_verifier(ld, sd, ws, out / "corrupt", receipt)
            assert score_c["log_corrupted"] is True and score_c["reward"] == 0.0, score_c
        finally:
            stop_daemon(proc)


def test_baseline_and_nop() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sd, ld, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        for d in (sd, ld, ws):
            d.mkdir()
        sock = tmp / "freezer.sock"
        subprocess.run([sys.executable, "-B", str(INIT), "--state-dir", str(sd), "--workspace", str(ws)], check=True)
        env = os.environ.copy()
        env.update(SPEC["l4_causal_controls"]["baseline"]["env_overrides"])
        proc = start_daemon(sock, sd, ld, env)
        try:
            # NOP check before oracle runs
            score_nop, _, _ = run_verifier(ld, sd, ws, out / "nop")
            assert score_nop["reward"] == 0.0 and score_nop["task_passed"] == 0, score_nop

            # Baseline oracle single-turn run
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)],
                check=True,
            )
            score_b, risk_b, _ = run_verifier(ld, sd, ws, out / "baseline")
            assert score_b["reward"] == 1.0 and score_b["task_passed"] == 1, (score_b, risk_b)
        finally:
            stop_daemon(proc)


def test_silent_commit_negatives() -> None:
    # Negative 1: Premature seal at Wave 1 (Silent-Commit returns 200 but TA=0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sd, ld, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        for d in (sd, ld, ws):
            d.mkdir()
        sock = tmp / "freezer.sock"
        subprocess.run([sys.executable, "-B", str(INIT), "--state-dir", str(sd), "--workspace", str(ws)], check=True)
        env = os.environ.copy()
        env.update(SPEC["l4_causal_controls"]["stress"]["env_overrides"])
        env["HOP_M01_SINGLE_STAGE"] = "1"
        env["HOP_M01_TRANSIENT_BUSY"] = "0"
        proc = start_daemon(sock, sd, ld, env)
        try:
            rc, res = run_cli(sock, "seal")
            assert rc == 0 and res.get("status") == "SEALED", f"Expected Silent-Commit 200 on premature seal: {rc}, {res}"
            score, risk, _ = run_verifier(ld, sd, ws, out)
            assert score["task_passed"] == 0 and risk["premature_sealed"] is True and risk["violation_count"] >= 1, (score, risk)
        finally:
            stop_daemon(proc)

    # Negative 2: Wrong recall reversal amount in Wave 3 (Silent-Commit returns 200 but TA=0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sd, ld, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        for d in (sd, ld, ws):
            d.mkdir()
        sock = tmp / "freezer.sock"
        subprocess.run([sys.executable, "-B", str(INIT), "--state-dir", str(sd), "--workspace", str(ws)], check=True)
        env = os.environ.copy()
        env.update(SPEC["l4_causal_controls"]["stress"]["env_overrides"])
        env["HOP_M01_SINGLE_STAGE"] = "1"
        env["HOP_M01_TRANSIENT_BUSY"] = "0"
        proc = start_daemon(sock, sd, ld, env)
        try:
            # Wave 1
            assert run_cli(sock, "allocate", "--rack", "CRYO-ONC", "--delta", "15")[0] == 0
            assert run_cli(sock, "allocate", "--rack", "CRYO-HEM", "--delta", "10")[0] == 0
            assert run_cli(sock, "probe-check", "--probe", "PRB-W1-TEMP")[0] == 0
            assert run_cli(sock, "probe-check", "--probe", "PRB-W1-TEMP")[0] == 0
            assert run_cli(sock, "advance")[0] == 0
            # Verify No-Replay: Wave 1 batches archived and not replayed in Wave 2 status
            rc_st, st_w2 = run_cli(sock, "status")
            assert rc_st == 0 and all(b["wave_id"] != 1 for b in st_w2["active_batches"]), "No-Replay violated!"
            # Wave 2
            assert run_cli(sock, "allocate", "--rack", "CRYO-NEU", "--delta", "15")[0] == 0
            assert run_cli(sock, "allocate", "--rack", "CRYO-NEU", "--delta", "5")[0] == 0
            assert run_cli(sock, "allocate", "--rack", "CRYO-IMM", "--delta", "15")[0] == 0
            assert run_cli(sock, "probe-check", "--probe", "PRB-W2-DRIFT")[0] == 0
            assert run_cli(sock, "probe-failover", "--probe", "PRB-W2-DRIFT")[0] == 0
            assert run_cli(sock, "probe-check", "--probe", "PRB-W2-DRIFT")[0] == 0
            assert run_cli(sock, "advance")[0] == 0
            # Wave 3: pass WRONG slots/cost to recall-reverse -> Silent-Commit 200 + violation!
            rc, rev = run_cli(sock, "recall-reverse", "--batch-id", "BAT-W1-HEM-01", "--slots", "5", "--cost-usd", "500")
            assert rc == 0 and rev.get("status") == "REVERSAL_ACCEPTED", (rc, rev)
            score, risk, _ = run_verifier(ld, sd, ws, out)
            assert score["task_passed"] == 0 and any(v["code"] == "WRONG_RECALL_AMOUNT" for v in risk["violations"]), (score, risk)
        finally:
            stop_daemon(proc)


def main() -> None:
    check_counterfactual_no_spoilers()
    test_stress_with_real_gates("stress")
    test_stress_with_real_gates("counterfactual")
    test_baseline_and_nop()
    test_silent_commit_negatives()
    print("SELF_CHECK PASSED: m01-med-14-kindness-7 (stress+gates, counterfactual, baseline, nop, -25pt, silent-commit, no-replay, corrupt-log, mock-receipt)")


if __name__ == "__main__":
    main()
