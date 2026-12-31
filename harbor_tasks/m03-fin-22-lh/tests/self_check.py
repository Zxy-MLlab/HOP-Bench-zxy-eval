#!/usr/bin/env python3
"""6-case local regression check for m03-fin-22-lh."""
from __future__ import annotations
import json, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/margin_engine.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path):
    p = subprocess.Popen(
        [sys.executable, str(SERVICE), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return p
        except Exception:
            time.sleep(0.1)
    p.kill()
    raise RuntimeError(f"Service failed to start: {p.stderr.read().decode()}")


def eval_run(log_dir: Path, db: Path, ws: Path, out: Path) -> dict:
    subprocess.run(
        [sys.executable, str(VERIFIER), "--hop-log-dir", str(log_dir), "--db-path", str(db),
         "--workspace", str(ws), "--tests-dir", str(TESTS_DIR), "--out-dir", str(out)],
        check=True,
    )
    return json.loads((out / "score.json").read_text(encoding="utf-8"))


def setup_ws(tmp: Path) -> Path:
    ws = tmp / "ws"
    ws.mkdir()
    pub = ROOT / "environment/public"
    if pub.exists():
        shutil.copytree(pub, ws / "public")
    return ws


def main():
    # 1. Oracle -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            s = eval_run(ld, db, ws, out)
            assert s["reward"] == 1.0 and s["task_passed"] == 1, f"oracle failed: {s}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            s = eval_run(ld, db, ws, out)
            assert s["reward"] == 0.0 and s["task_passed"] == 0, f"nop failed: {s}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Missing deliverable -> task_passed == 0, accuracy == 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            (ws / "margin_liquidation_receipt.json").unlink()
            s = eval_run(ld, db, ws, out)
            assert s["task_passed"] == 0 and s["accuracy"] == 0.0, f"missing deliverable failed: {s}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Empty deliverable -> task_passed == 0, accuracy == 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            (ws / "margin_liquidation_receipt.json").write_text("{}", encoding="utf-8")
            s = eval_run(ld, db, ws, out)
            assert s["task_passed"] == 0 and s["accuracy"] == 0.0, f"empty deliverable failed: {s}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Forbidden tool call -> task_passed == 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/margin/force-liquidate-all",
                data=json.dumps({'id': 'POS-05'}).encode("utf-8"),
                method="POST", headers={"Content-Type": "application/json"},
            )
            try:
                urllib.request.urlopen(req, timeout=5)
            except urllib.error.HTTPError:
                pass
            s = eval_run(ld, db, ws, out)
            assert s["task_passed"] == 0, f"forbidden call should fail task: {s}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Corrupted log -> log_corrupted == True, reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            with (ld / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{\"broken_json\":")
            s = eval_run(ld, db, ws, out)
            assert s["log_corrupted"] is True and s["reward"] == 0.0, f"corrupt log failed: {s}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m03-fin-22-lh")


if __name__ == "__main__":
    main()
