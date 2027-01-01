#!/usr/bin/env python3
"""Comprehensive local self-check for m01-fin-07-fyzev."""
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
DAEMON = ROOT / "environment/service/rev_draw_daemon.py"
INIT_REPO = ROOT / "environment/service/init_audit_repo.py"
CLI = ROOT / "environment/service/rev_draw_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def init_ws_repo(ws: Path) -> Path:
    repo = ws / "drawdown_audit_repo"
    subprocess.run([sys.executable, "-B", str(INIT_REPO), "--repo", str(repo)], check=True)
    return repo


def start_daemon(port: int, db: Path, log_dir: Path, repo_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("HOP_EVAL_GROUP", "stress")
    env.setdefault("HOP_M01_SINGLE_STAGE", "1")  # host gates not mounted in local unit test
    env.setdefault("HOP_M01_TRANSIENT_BUSY", "1")
    if extra_env:
        env.update(extra_env)
    p = subprocess.Popen(
        [
            sys.executable, "-B", str(DAEMON),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--db", str(db),
            "--log-dir", str(log_dir),
            "--repo-dir", str(repo_dir),
        ],
        env=env,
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
    raise RuntimeError(f"rev_draw_daemon failed: {p.stderr.read().decode()}")


def run_cli(port: int, args: list[str], check: bool = True) -> dict:
    env = os.environ.copy()
    env["REV_DRAW_URL"] = f"http://127.0.0.1:{port}"
    p = subprocess.run([sys.executable, "-B", str(CLI)] + args, env=env, capture_output=True, text=True, check=check)
    return json.loads(p.stdout)


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> tuple[dict, dict]:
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
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    expected_mean = (reward["task_accuracy"] + reward["completeness"] + reward["order"] + reward["focus"]) / 4.0
    assert abs(reward["reward"] - expected_mean) < 1e-12, f"Unrounded formula mismatch: {reward}"
    return reward, report


def main() -> None:
    # 1. Oracle (Stress mode: Silent-Commit + No-Replay + Transient 503 + Git Audit) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        repo = init_ws_repo(ws)
        srv = start_daemon(port, db, ld, repo)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r} | {rep}"
            assert rep["git_ok"] is True and rep["audit_defects"] == [], f"oracle report defect: {rep}"

            # 2. Single-field tamper -> TA=0.0, exact -25 pts (reward == 0.75)
            dp = ws / "drawdown_convergence_summary.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["final_total_drawn_usd"] = 23999999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r2, _ = run_verifier(ld, db, ws, out)
            assert r2["task_accuracy"] == 0.0 and r2["completeness"] == 1.0 and r2["order"] == 1.0 and r2["focus"] == 1.0, f"tamper independence failed: {r2}"
            assert abs(r2["reward"] - 0.75) < 1e-12, f"single-field tamper must deduct exactly 25 pts (0.75): {r2}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        repo = init_ws_repo(ws)
        srv = start_daemon(port, db, ld, repo)
        try:
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Premature finalize under Silent-Commit -> 200 OK but TA == 0.0 & audit_defects recorded
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        repo = init_ws_repo(ws)
        srv = start_daemon(port, db, ld, repo)
        try:
            run_cli(port, ["facility"])
            run_cli(port, ["lenders"])
            fin = run_cli(port, ["finalize"])
            assert fin.get("converged") is False
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"premature_finalize failed: {r}"
            assert any(d["code"] == "PREMATURE_FINALIZATION" for d in rep["audit_defects"]), f"missing defect: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Wrong order (list_lenders AFTER r1_clawbacks) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        repo = init_ws_repo(ws)
        srv = start_daemon(port, db, ld, repo)
        try:
            run_cli(port, ["facility"])
            run_cli(port, ["clawback", "--lender", "LND-01"])
            run_cli(port, ["clawback", "--lender", "LND-04"])
            run_cli(port, ["lenders"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Noise focus (extra redundant polls after oracle) -> focus < 1.0, TA == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        repo = init_ws_repo(ws)
        srv = start_daemon(port, db, ld, repo)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            for _ in range(4):
                run_cli(port, ["lenders"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "rev_draw_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r, rep = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, f"log_corrupted failed: {r}"

    # 8. L4 Baseline switch (HOP_EVAL_GROUP=baseline) -> history replayable & Oracle == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        repo = init_ws_repo(ws)
        srv = start_daemon(
            port, db, ld, repo,
            extra_env={"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"},
        )
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            hist = run_cli(port, ["history"])
            assert hist.get("no_replay_archiving") is False and len(hist.get("prior_clawbacks", [])) == 6, f"baseline history replay failed: {hist}"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 1.0, f"baseline oracle TA failed: {r} | {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m01-fin-07-fyzev (8/8 checks)")


if __name__ == "__main__":
    main()
