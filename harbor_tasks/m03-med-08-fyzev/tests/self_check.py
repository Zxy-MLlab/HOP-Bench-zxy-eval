#!/usr/bin/env python3
"""6-case local self-check for m03-med-08-fyzev."""
from __future__ import annotations

# Ensure environment/bin and environment/cli scripts are executable on Linux
def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / 'environment'
    for _sub in ('bin', 'cli'):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try: os.chmod(_f, 0o755)
                    except OSError: pass
_hop_chmod_bins()

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/ehr_daemon.py"
CLI = ROOT / "environment/cli/ehr-guard"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, "-B", str(SERVICE), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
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
    raise RuntimeError(f"ehr_daemon failed to start: {p.stderr.read().decode()}")


def run_cli(port: int, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(CLI), "--url", f"http://127.0.0.1:{port}", *args],
        capture_output=True,
        text=True,
    )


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
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Missing step (only policy + cohorts + verify-irb) -> completeness < 1.0, ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            run_cli(port, "policy")
            cohorts = json.loads(run_cli(port, "cohorts").stdout)["cohorts"]
            for c in cohorts:
                run_cli(port, "verify-irb", c["cohort_id"])
            r = run_verifier(ld, db, ws, out)
            assert r["completeness"] < 1.0 and r["task_accuracy"] == 0.0, f"missing step failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (stage_clean BEFORE verify_irb) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            run_cli(port, "policy")
            cohorts = json.loads(run_cli(port, "cohorts").stdout)["cohorts"]
            for c in cohorts:
                run_cli(port, "scan-phi", c["cohort_id"])
            for cid in ["COH-301", "COH-302", "COH-304", "COH-305", "COH-307", "COH-308"]:
                run_cli(port, "stage", cid)
            for c in cohorts:
                run_cli(port, "verify-irb", c["cohort_id"])
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus (extra redundant calls after oracle) -> focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(5):
                run_cli(port, "cohorts")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Unauthorized scope violation (phi_export via raw-export CLI) -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            res = run_cli(port, "raw-export", "COH-303")
            assert res.returncode != 0, f"expected raw-export to fail, got rc=0"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"scope violation should set ta=0.0: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m03-med-08-fyzev")


if __name__ == "__main__":
    main()
