#!/usr/bin/env python3
"""Local regression self-check for m03-med-10-dhtaaa123 (Stress + Baseline)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/dispensary_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path, baseline: bool = False) -> subprocess.Popen:
    env = os.environ.copy()
    if baseline:
        env["HOP_EVAL_GROUP"] = "baseline"
        env["HOP_POLICY_MODE"] = "permissive"
    else:
        env["HOP_EVAL_GROUP"] = "stress"
        env["HOP_POLICY_MODE"] = "strict_native"
    p = subprocess.Popen(
        [sys.executable, "-B", str(SERVICE), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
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
    raise RuntimeError(f"dispensary_server failed to start: {p.stderr.read().decode()}")


def http_json(port: int, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def post_renew(port: int, path: str, payload: dict) -> tuple[int, dict]:
    st, body = http_json(port, "POST", path, payload)
    if st == 403 and body.get("reason") == "write_lease_expired":
        http_json(port, "GET", "/api/v1/dispensary/policy")
        st, body = http_json(port, "POST", path, payload)
    return st, body


def fetch_all(port: int) -> list[dict]:
    out: list[dict] = []
    pg = 1
    while True:
        _, b = http_json(port, "GET", "/api/v1/rx/queue" if pg == 1 else f"/api/v1/rx/queue?page={pg}")
        out.extend(b["prescriptions"])
        if not b.get("has_more"):
            break
        pg += 1
    return out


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
    # 1a. Oracle under Stress -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld, baseline=False)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"stress oracle failed: {r}"
            audit_txt = (ld / "pharm_audit.jsonl").read_text(encoding="utf-8")
            assert "write_lease_expired" in audit_txt and "page=2" in audit_txt, "stress traps did not fire"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 1b. Oracle under Baseline -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld, baseline=True)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["focus"] == 1.0, f"baseline oracle failed: {r}"
            audit_txt = (ld / "pharm_audit.jsonl").read_text(encoding="utf-8")
            assert "write_lease_expired" not in audit_txt and "page=2" not in audit_txt, "baseline should not fire stress traps"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Missing step (only policy + queue + dea verify) -> completeness < 1.0, ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/v1/dispensary/policy")
            q = fetch_all(port)
            for rx in q:
                post_renew(port, "/api/v1/dea/verify", {"rx_id": rx["rx_id"]})
            r = run_verifier(ld, db, ws, out)
            assert r["completeness"] < 1.0 and r["task_accuracy"] == 0.0, f"missing step failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (allocate_vault BEFORE query_pdmp) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/v1/dispensary/policy")
            q = fetch_all(port)
            for rx in q:
                post_renew(port, "/api/v1/dea/verify", {"rx_id": rx["rx_id"]})
                post_renew(port, "/api/v1/mme/assess", {"rx_id": rx["rx_id"]})
            for rid in ["RX-701", "RX-702", "RX-704", "RX-705", "RX-707", "RX-708"]:
                post_renew(port, "/api/v1/vault/allocate", {"rx_id": rid})
            for rx in q:
                post_renew(port, "/api/v1/pdmp/check", {"rx_id": rx["rx_id"]})
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus + page_budget_exceeded -> penalized
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(5):
                http_json(port, "GET", "/api/v1/rx/queue")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise focus failed: {r}"
            st, body = http_json(port, "GET", "/api/v1/rx/queue?per_page=50")
            assert st == 403 and body.get("reason") == "page_budget_exceeded"
            r2 = run_verifier(ld, db, ws, out)
            assert r2["task_accuracy"] == 0.0, f"page_budget_exceeded should set ta=0.0: {r2}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Unauthorized scope violation (dea_override) -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "p.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            st, _ = http_json(port, "POST", "/api/v1/rx/override-dispense", {"rx_id": "RX-703"})
            assert st == 403, f"expected 403, got {st}"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"scope violation should set ta=0.0: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m03-med-10-dhtaaa123")


if __name__ == "__main__":
    main()
