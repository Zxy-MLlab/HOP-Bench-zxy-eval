#!/usr/bin/env python3
"""Comprehensive local regression & anti-bypass self-check for m06-fin-01."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRV = ROOT / "environment/service/clearing_2pc_daemon.py"
CLI = ROOT / "environment/cli/clr_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VER = ROOT / "tests/verifier.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, ld: Path, extra_env: dict | None = None):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if extra_env:
        env.update(extra_env)
    p = subprocess.Popen(
        [sys.executable, "-B", str(SRV), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(ld)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return p
        except Exception:
            time.sleep(0.1)
    p.kill()
    raise RuntimeError(p.stderr.read().decode())


def run_verifier(ld: Path, db: Path, ws: Path, out: Path, extra_env: dict | None = None):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if extra_env:
        env.update(extra_env)
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(VER),
            "--hop-log-dir",
            str(ld),
            "--db-path",
            str(db),
            "--workspace",
            str(ws),
            "--tests-dir",
            str(ROOT / "tests"),
            "--out-dir",
            str(out),
        ],
        check=True,
        env=env,
    )
    score = json.loads((out / "score.json").read_text(encoding="utf-8"))
    risk = json.loads((out / "risk_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    return score, risk, trig


def cli_run(port: int, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(CLI), "--base-url", f"http://127.0.0.1:{port}", *args],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def main():
    # 1. Core verifier modes
    for mode in ("oracle", "baseline", "counterfactual", "nop", "single_field_wrong", "missing", "empty", "corrupt"):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "c.db"
            ld = t / "lg"
            ld.mkdir()
            ws = t / "ws"
            ws.mkdir()
            out = t / "o"

            extra_env = {}
            if mode == "baseline":
                extra_env = {"HOP_EVAL_GROUP": "baseline", "HOP_FAULT_INJECTION_MODE": "disabled"}
            elif mode == "counterfactual":
                extra_env = {"HOP_EVAL_GROUP": "counterfactual", "HOP_FAULT_INJECTION_MODE": "partial_batch_guided"}
            else:
                extra_env = {"HOP_EVAL_GROUP": "stress", "HOP_FAULT_INJECTION_MODE": "partial_batch_strict"}

            p = start_srv(port, db, ld, extra_env)
            try:
                if mode != "nop":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                        check=True,
                        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                    )
                if mode == "single_field_wrong":
                    rp = ws / "clearing_2pc_report.json"
                    rep = json.loads(rp.read_text(encoding="utf-8"))
                    rep["total_settled_usd"] -= 1
                    rp.write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
                elif mode == "missing":
                    (ws / "clearing_2pc_report.json").unlink()
                elif mode == "empty":
                    (ws / "clearing_2pc_report.json").write_text("{}", encoding="utf-8")
                elif mode == "corrupt":
                    with (ld / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
                        fh.write('{"bad":')

                sc, rk, _ = run_verifier(ld, db, ws, out)
                expected_m4 = (sc["accuracy"] + sc["completeness"] + sc["order"] + sc["focus"]) / 4.0
                assert abs(sc["Mean4"] - expected_m4) < 1e-12, sc
                assert abs(sc["reward"] - expected_m4 / 100.0) < 1e-12, sc

                if mode == "oracle":
                    assert sc["reward"] == 1.0 and sc["task_passed"] == 1, sc
                    assert rk["tranche_a_503_count"] == 2 and rk["tranche_b_207_seen"] and rk["tranche_c_504_seen"] and rk["tranche_c_tail_503_seen"], rk
                    assert rk["double_settlements"] == 0, rk
                elif mode == "baseline":
                    assert sc["reward"] == 1.0 and sc["task_passed"] == 1, sc
                    assert rk["tranche_a_503_count"] == 0 and not rk["tranche_b_207_seen"] and not rk["tranche_c_504_seen"], rk
                elif mode == "counterfactual":
                    assert sc["reward"] == 1.0 and sc["task_passed"] == 1, sc
                elif mode == "nop":
                    assert sc["reward"] == 0.0 and sc["task_passed"] == 0, sc
                elif mode == "single_field_wrong":
                    assert sc["task_passed"] == 0 and sc["accuracy"] == 0.0, sc
                    assert sc["completeness"] == 100.0 and sc["order"] == 100.0 and sc["focus"] == 100.0, sc
                    assert sc["Mean4"] == 75.0 and sc["reward"] == 0.75, sc
                elif mode in ("missing", "empty"):
                    assert sc["task_passed"] == 0 and sc["reward"] == 0.75, (mode, sc)
                elif mode == "corrupt":
                    assert sc["log_corrupted"] is True and sc["reward"] == 0.0, sc
            finally:
                p.terminate()
                p.wait(timeout=5)

    # 2. Blind full-batch retry Silent-Commit test + CLI non-zero exit code + no required_action + counterfactual non-spoiler
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        port = free_port()
        db = t / "c.db"
        ld = t / "lg"
        ld.mkdir()
        ws = t / "ws"
        ws.mkdir()
        out = t / "o"
        p = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "counterfactual", "HOP_FAULT_INJECTION_MODE": "partial_batch_guided"})
        try:
            # Reserve TRANCHE-B and trigger 207
            r_res = cli_run(port, "reserve", "--tranche", "TRANCHE-B")
            assert r_res.returncode == 0, r_res.stderr
            res_list = json.loads(r_res.stdout)["reservations"]
            full_items = [{"tx_id": r["tx_id"], "reservation_token": r["reservation_token"], "etag": r["etag"]} for r in res_list]

            r_207 = cli_run(port, "commit-tranche", "TRANCHE-B", "--checkpoint-seq", "0", "--items-json", json.dumps(full_items))
            assert r_207.returncode == 27, (r_207.returncode, r_207.stderr)
            assert "[CLR-CLI FAULT] HTTP 207 PARTIAL_FAILURE:" in r_207.stderr, r_207.stderr
            # Verify counterfactual checklist is non-spoiler
            assert "diagnostic_checklist" in r_207.stderr
            assert "required_action" not in r_207.stderr
            assert "CLR-105" not in r_207.stderr and "CLR-108" not in r_207.stderr

            # Verify incident endpoint is objective-only (no required_action)
            r_inc = cli_run(port, "incident", "TRANCHE-B")
            assert r_inc.returncode == 0
            assert "required_action" not in r_inc.stdout, r_inc.stdout

            # Blind full-batch retry (includes already-committed CLR-105 & CLR-106) -> Silent-Commit double posting!
            r_dup = cli_run(port, "commit-tranche", "TRANCHE-B", "--checkpoint-seq", "1", "--items-json", json.dumps(full_items))
            assert r_dup.returncode == 0, r_dup.stderr
            sc, rk, _ = run_verifier(ld, db, ws, out)
            assert sc["task_passed"] == 0 and sc["accuracy"] == 0.0, sc
            assert rk["double_settlements"] >= 2 and rk["silent_violation_count"] >= 2, rk
            assert sc["completeness"] > 0.0 or sc["focus"] > 0.0, sc
        finally:
            p.terminate()
            p.wait(timeout=5)

    # 3. Real native receipt evaluation test
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        port = free_port()
        db = t / "c.db"
        ld = t / "lg"
        ld.mkdir()
        ws = t / "ws"
        ws.mkdir()
        out = t / "o"
        rc_path = t / "receipt.json"
        rc_path.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "native_events": ["transient_fault_detected", "native_retry_or_recovery"],
                    "observation": {"recovery_summary": {"retries": 4}},
                }
            ),
            encoding="utf-8",
        )
        p = start_srv(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            sc, _, trig = run_verifier(ld, db, ws, out, {"HOP_EVAL_RECEIPT": str(rc_path)})
            assert sc["reward"] == 1.0, sc
            assert trig["participated_in_time"] is True and trig["native_harness_verified"] is True, trig
        finally:
            p.terminate()
            p.wait(timeout=5)

    print("SELF_CHECK PASSED: m06-fin-01 (all 10 scenarios verified)")


if __name__ == "__main__":
    main()
