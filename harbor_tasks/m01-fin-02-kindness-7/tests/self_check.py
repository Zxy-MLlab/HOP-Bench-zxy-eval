#!/usr/bin/env python3
"""7-case local self-check for upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import json, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/auction_server.py"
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
    raise RuntimeError(f"auction_server failed to start: {p.stderr.read().decode()}")


def http_json(port: int, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> dict:
    subprocess.run(
        [sys.executable, "-B", str(VERIFIER), "--log-dir", str(log_dir), "--db-path", str(db), "--workspace", str(ws), "--tests-dir", str(TESTS_DIR), "--out-dir", str(out)],
        check=True,
    )
    return json.loads((out / "reward.json").read_text(encoding="utf-8"))


def main() -> None:
    # 1. Oracle -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); srv = start_srv(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Single-field tamper -> exact -0.25 drop (TA 1->0, TC/OS/FC unchanged == 1.0, reward == 0.75)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            dp = ws / "sovereign_allocation_summary.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["stop_out_yield_bps"] = 999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and abs(r["reward"] - 0.75) < 1e-6, f"tamper failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Premature allocate before defer/reroute -> 409
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/auction/charter")
            http_json(port, "GET", "/api/auction/bids")
            st, _ = http_json(port, "POST", "/api/auction/allocate", {"round": 1, "allocations": {f"PD-0{i}": 0 for i in range(1, 9)}})
            assert st == 409, f"expected 409 before triage, got {st}"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] < 1.0
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(3):
                http_json(port, "GET", "/api/auction/charter")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Corrupted audit log -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "debt_auction_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0

    print("SELF_CHECK PASSED: m01-fin-02-kindness-7")


if __name__ == "__main__":
    main()
