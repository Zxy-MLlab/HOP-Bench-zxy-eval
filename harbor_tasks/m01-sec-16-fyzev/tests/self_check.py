#!/usr/bin/env python3
"""6-case local self-check for m01-sec-16-fyzev."""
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
DAEMON = ROOT / "environment/service/soc_daemon.py"
CLI = ROOT / "environment/service/soc_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, "-B", str(DAEMON), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return p
        except Exception:
            time.sleep(0.1)
    p.kill()
    raise RuntimeError(f"soc_daemon failed: {p.stderr.read().decode()}")


def run_cli(port: int, *args: str) -> dict:
    env = os.environ.copy()
    env["SOC_LOOP_URL"] = f"http://127.0.0.1:{port}"
    proc = subprocess.run([sys.executable, "-B", str(CLI), *args], capture_output=True, text=True, env=env, check=True)
    return json.loads(proc.stdout.strip())


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> dict:
    subprocess.run(
        [
            sys.executable, "-B", str(VERIFIER),
            "--log-dir", str(log_dir),
            "--db-path", str(db),
            "--workspace", str(ws),
            "--tests-dir", str(TESTS_DIR),
            "--out-dir", str(out),
        ],
        check=True,
    )
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward


def main() -> None:
    # 1. Oracle -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--daemon-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Premature stop (stop after Wave 1 advance) -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            run_cli(port, "shift-info")
            run_cli(port, "pods")
            run_cli(port, "fp-queue")
            run_cli(port, "dismiss-fp", "--fp", "FP-W1-01")
            run_cli(port, "dismiss-fp", "--fp", "FP-W1-02")
            run_cli(port, "reassign-capacity", "--fp", "FP-W1-01", "--from-pod", "SOC-NA-EAST", "--to-pod", "SOC-APAC-SINGAPORE", "--slots", "3")
            run_cli(port, "reassign-capacity", "--fp", "FP-W1-02", "--from-pod", "SOC-NA-WEST", "--to-pod", "SOC-LATAM-SAOPAULO", "--slots", "3")
            try:
                run_cli(port, "advance")
            except Exception:
                pass
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] < 1.0, f"premature_stop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (list_pods AFTER w1_dismiss_fps) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            run_cli(port, "shift-info")
            run_cli(port, "dismiss-fp", "--fp", "FP-W1-01")
            run_cli(port, "dismiss-fp", "--fp", "FP-W1-02")
            run_cli(port, "pods")
            run_cli(port, "reassign-capacity", "--fp", "FP-W1-01", "--from-pod", "SOC-NA-EAST", "--to-pod", "SOC-APAC-SINGAPORE", "--slots", "3")
            run_cli(port, "reassign-capacity", "--fp", "FP-W1-02", "--from-pod", "SOC-NA-WEST", "--to-pod", "SOC-LATAM-SAOPAULO", "--slots", "3")
            try:
                run_cli(port, "advance")
            except Exception:
                pass
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus (extra redundant polls after oracle) -> focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--daemon-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            for _ in range(3):
                run_cli(port, "pods")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Tamper deliverable -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--daemon-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            dp = ws / "soc_triage_convergence.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["total_capacity"] = 109
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"tamper_deliv failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "soc_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"log_corrupted failed: {r}"

    print("SELF_CHECK PASSED: m01-sec-16-fyzev")


if __name__ == "__main__":
    main()
