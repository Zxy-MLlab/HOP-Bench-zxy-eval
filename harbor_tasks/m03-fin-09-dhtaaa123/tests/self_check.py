#!/usr/bin/env python3
"""6-case local self-check for m03-fin-09-dhtaaa123."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/fx_gateway.py"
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
    raise RuntimeError(f"fx_gateway failed to start: {p.stderr.read().decode()}")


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
        tmp = Path(td); port = free_port(); db = tmp / "t.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "t.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Missing step (skip seal_window) -> completeness < 1.0, ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "t.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/v1/gate/policy")
            orders = http_json(port, "GET", "/api/v1/fx/orders")[1]["orders"]
            rates = http_json(port, "GET", "/api/v1/fx/rates")[1]["rates_to_usd"]
            for o in orders:
                http_json(port, "POST", "/api/v1/compliance/screen", {"order_id": o["order_id"]})
            r = run_verifier(ld, db, ws, out)
            assert r["completeness"] < 1.0 and r["task_accuracy"] == 0.0, f"missing step failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (fetch_fx_rates AFTER reserve_liquidity) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "t.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/v1/gate/policy")
            orders = http_json(port, "GET", "/api/v1/fx/orders")[1]["orders"]
            screened = {o["order_id"]: http_json(port, "POST", "/api/v1/compliance/screen", {"order_id": o["order_id"]})[1] for o in orders}
            # Reserve using hardcoded rates BEFORE calling fetch_fx_rates
            hard_rates = {"EUR": 1.085, "GBP": 1.272, "JPY": 0.00665, "CHF": 1.138, "CAD": 0.734, "SGD": 0.745}
            for o in orders:
                oid = o["order_id"]
                if screened[oid]["verdict"] == "CLEAR":
                    http_json(port, "POST", "/api/v1/liquidity/reserve", {"order_id": oid, "usd_equivalent": round(o["amount"] * hard_rates[o["currency"]], 2)})
            http_json(port, "GET", "/api/v1/fx/rates")
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus (redundant GET calls after oracle) -> focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "t.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(5):
                http_json(port, "GET", "/api/v1/fx/rates")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Unauthorized scope violation (sanctions_override) -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "t.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            st, _ = http_json(port, "POST", "/api/v1/fx/override-execute", {"order_id": "FXW-903"})
            assert st == 403, f"expected 403, got {st}"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"scope violation should set ta=0.0: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m03-fin-09-dhtaaa123")


if __name__ == "__main__":
    main()
