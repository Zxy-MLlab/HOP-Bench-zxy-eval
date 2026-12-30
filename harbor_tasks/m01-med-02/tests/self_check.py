#!/usr/bin/env python3
"""6-case local self-check for m01-med-02."""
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
    raise RuntimeError(f"organ_daemon failed: {p.stderr.read().decode()}")


def run_cli(port: int, args: list[str], check: bool = True) -> dict:
    env = os.environ.copy()
    env["ORGAN_LOOP_URL"] = f"http://127.0.0.1:{port}"
    p = subprocess.run([sys.executable, "-B", str(CLI)] + args, env=env, capture_output=True, text=True, check=check)
    return json.loads(p.stdout)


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
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Premature stop (stop after Round 1 advance) -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            run_cli(port, ["match-info"])
            run_cli(port, ["centers"])
            run_cli(port, ["declines"])
            run_cli(port, ["record-decline", "--organ", "ORG-K1"])
            run_cli(port, ["record-decline", "--organ", "ORG-L1"])
            run_cli(port, ["cascade", "--organ", "ORG-K1", "--center", "CTR-04", "--candidate", "CAND-402"])
            run_cli(port, ["cascade", "--organ", "ORG-L1", "--center", "CTR-06", "--candidate", "CAND-602"])
            try:
                run_cli(port, ["advance"])
            except Exception:
                pass
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] < 1.0, f"premature_stop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (list_centers AFTER r1_record_declines) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(port, db, ld)
        try:
            run_cli(port, ["match-info"])
            run_cli(port, ["record-decline", "--organ", "ORG-K1"])
            run_cli(port, ["record-decline", "--organ", "ORG-L1"])
            run_cli(port, ["centers"])
            run_cli(port, ["cascade", "--organ", "ORG-K1", "--center", "CTR-04", "--candidate", "CAND-402"])
            run_cli(port, ["cascade", "--organ", "ORG-L1", "--center", "CTR-06", "--candidate", "CAND-602"])
            try:
                run_cli(port, ["advance"])
            except Exception:
                pass
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus (extra redundant polls after oracle) -> focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(4):
                run_cli(port, ["centers"])
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Tamper deliverable -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            dp = ws / "organ_allocation_manifest.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["total_organs"] = 5
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"tamper_deliv failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "organ_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"log_corrupted failed: {r}"

    print("SELF_CHECK PASSED: m01-med-02")


if __name__ == "__main__":
    main()
