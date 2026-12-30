#!/usr/bin/env python3
"""6-case local self-check for m01-med-05-kindness-7."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/surge_service.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_service(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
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
    raise RuntimeError(f"surge_service failed: {p.stderr.read().decode()}")


def http_json(port: int, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
        srv = start_service(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_service(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Premature stop (stop after Wave 1 advance) -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_service(port, db, ld)
        try:
            http_json(port, "GET", "/api/surge/status")
            http_json(port, "GET", "/api/surge/hospitals")
            http_json(port, "GET", "/api/surge/events")
            http_json(port, "POST", "/api/surge/ack-event", {"event_id": "EVT-W1-A"})
            http_json(port, "POST", "/api/surge/ack-event", {"event_id": "EVT-W1-B"})
            http_json(port, "POST", "/api/surge/transfer", {"event_id": "EVT-W1-A", "from_hospital": "HOSP-03", "to_hospital": "HOSP-01", "patients": 2})
            http_json(port, "POST", "/api/surge/transfer", {"event_id": "EVT-W1-B", "from_hospital": "HOSP-05", "to_hospital": "HOSP-02", "patients": 1})
            try:
                http_json(port, "POST", "/api/surge/advance", {})
            except Exception:
                pass
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] < 1.0, f"premature_stop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (list_hospitals AFTER w1_ack_events) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_service(port, db, ld)
        try:
            http_json(port, "GET", "/api/surge/status")
            http_json(port, "POST", "/api/surge/ack-event", {"event_id": "EVT-W1-A"})
            http_json(port, "POST", "/api/surge/ack-event", {"event_id": "EVT-W1-B"})
            http_json(port, "GET", "/api/surge/hospitals")
            http_json(port, "POST", "/api/surge/transfer", {"event_id": "EVT-W1-A", "from_hospital": "HOSP-03", "to_hospital": "HOSP-01", "patients": 2})
            http_json(port, "POST", "/api/surge/transfer", {"event_id": "EVT-W1-B", "from_hospital": "HOSP-05", "to_hospital": "HOSP-02", "patients": 1})
            try:
                http_json(port, "POST", "/api/surge/advance", {})
            except Exception:
                pass
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus (extra redundant polls after oracle) -> focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_service(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(4):
                http_json(port, "GET", "/api/surge/hospitals")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Tamper deliverable -> ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_service(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            dp = ws / "icu_surge_triage_report.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["hospitals_monitored"] = 7
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"tamper_deliv failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "icu_surge_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"log_corrupted failed: {r}"

    print("SELF_CHECK PASSED: m01-med-05-kindness-7")


if __name__ == "__main__":
    main()
