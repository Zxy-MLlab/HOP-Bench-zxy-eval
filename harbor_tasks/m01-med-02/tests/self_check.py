#!/usr/bin/env python3
"""Comprehensive local self-check for m01-med-02."""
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
DAEMON = ROOT / "environment/service/organ_daemon.py"
CLI = ROOT / "environment/service/organ_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("HOP_EVAL_GROUP", "stress")
    env["HOP_M01_SINGLE_STAGE"] = "1"
    if extra_env:
        env.update(extra_env)
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(DAEMON),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            str(db),
            "--log-dir",
            str(log_dir),
        ],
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
    raise RuntimeError(f"organ_daemon failed: {p.stderr.read().decode()}")


def run_cli(port: int, args: list[str], check: bool = True) -> dict:
    env = os.environ.copy()
    env["ORGAN_LOOP_URL"] = f"http://127.0.0.1:{port}"
    p = subprocess.run([sys.executable, "-B", str(CLI)] + args, env=env, capture_output=True, text=True, check=check)
    return json.loads(p.stdout)


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> tuple[dict, dict]:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(VERIFIER),
            "--log-dir",
            str(log_dir),
            "--db-path",
            str(db),
            "--workspace",
            str(ws),
            "--tests-dir",
            str(TESTS_DIR),
            "--out-dir",
            str(out),
        ],
        check=True,
    )
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    expected_avg = (reward["task_accuracy"] + reward["completeness"] + reward["order"] + reward["focus"]) / 4.0
    assert abs(reward["reward"] - expected_avg) < 1e-12, f"Unrounded formula mismatch: {reward}"
    return reward, report


def main() -> None:
    # 1. Oracle under stress (Silent-Commit + No-Replay + Transient-Busy) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, (r, rep)
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. Oracle under baseline (no-replay off, silent-commit off) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld, extra_env={"HOP_EVAL_GROUP": "baseline"})
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0, (r, rep)
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, r
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Single-field tamper on deliverable -> TA=0.0, TC=OS=FC=1.0, reward=0.75 (exact -25 pts)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            dp = ws / "organ_allocation_manifest.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["effective_hla_score_sum"] = 116  # forgot Stage 3 amendment
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0 and r["reward"] == 0.75, r
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Silent-Commit lab_ack mismatch + premature lock -> TA=0.0, audit_defects > 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            run_cli(port, ["match-info"])
            run_cli(port, ["centers"])
            # Stop early on LAB-NORTH idle heartbeat (page 1 only) and submit wrong ack
            run_cli(port, ["lab-feed", "--lab", "LAB-NORTH", "--cursor", "0"])
            res = run_cli(port, ["lab-ack", "--lab", "LAB-NORTH", "--entry-count", "2", "--checksum-score", "30"])
            assert res["status"] == "RECONCILED"  # Silent-Commit accepts it!
            # Premature lock in Round 1
            lock_res = run_cli(port, ["lock-allocation"])
            assert lock_res["converged"] is False
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and len(rep["audit_defects"]) >= 2, (r, rep)
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Wrong order (list_centers after r1_process_declines) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            run_cli(port, ["match-info"])
            run_cli(port, ["record-decline", "--organ", "ORG-K1"])
            run_cli(port, ["record-decline", "--organ", "ORG-L1"])
            run_cli(port, ["centers"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, r
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Noise focus (extra redundant polls after oracle) -> focus < 1.0, TA == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            for _ in range(3):
                run_cli(port, ["centers"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, r
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 8. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "clinical_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r, rep = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, (r, rep)

    print("SELF_CHECK PASSED: m01-med-02 (8/8 cases)")


if __name__ == "__main__":
    main()
