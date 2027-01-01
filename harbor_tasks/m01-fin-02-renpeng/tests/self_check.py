#!/usr/bin/env python3
"""12-case local self-check for m01-fin-02-renpeng (Multi-Branch Books + Supersedes + Silent-Commit + Precision Async Queue)."""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/rebal_daemon.py"
CLI = ROOT / "environment/cli/fut-rebal"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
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
    raise RuntimeError(f"rebal_daemon failed to start: {p.stderr.read().decode()}")


def run_cli(port: int, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["FUT_REBAL_URL"] = f"http://127.0.0.1:{port}"
    return subprocess.run(
        [sys.executable, "-B", str(CLI), *args],
        env=env,
        capture_output=True,
        text=True,
    )


def http_json(port: int, method: str, path: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=b"{}" if method == "POST" else None,
        headers={"Content-Type": "application/json"} if method == "POST" else {},
        method=method,
    )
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
    # 1. Oracle -> 1.0 (under default stress mode)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "m.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_TRANSIENT_BUSY": "1"})
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "m.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Premature stop (Silent-Commit close in Round 1 succeeds HTTP 200 with provisional_seal=True -> TA=0.0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "m.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            assert run_cli(port, "rules").returncode == 0
            assert run_cli(port, "pool").returncode == 0
            assert run_cli(port, "call-margin", "--round", "1", "--calls-json", '{"CM-11": 30, "CM-12": 40}').returncode == 0
            cl = run_cli(port, "close")
            assert cl.returncode == 0 and json.loads(cl.stdout)["provisional_seal"] is True
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and 0.0 < r["completeness"] < 1.0, f"premature_stop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong order (call-margin BEFORE rules) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "m.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld)
        try:
            assert run_cli(port, "pool").returncode == 0
            assert run_cli(port, "call-margin", "--round", "1", "--calls-json", '{"CM-11": 30, "CM-12": 40}').returncode == 0
            assert run_cli(port, "rules").returncode == 0
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus (redundant CLI calls after oracle) -> focus < 1.0, ta == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "m.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            for _ in range(3):
                assert run_cli(port, "rules").returncode == 0
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Single-field tamper & single-field omission -> exact 25-point drop (reward == 0.75)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "m.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            dp = ws / "futures_margin_rebalance.json"
            orig = json.loads(dp.read_text(encoding="utf-8"))

            tampered = dict(orig)
            tampered["effective_book_delta_k"] = orig["effective_book_delta_k"] + 1
            dp.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"single_field_tamper metrics failed: {r}"
            assert abs(r["reward"] - 0.75) < 1e-12, f"single_field_tamper must drop exactly 25 pts (0.75): {r}"

            omitted = dict(orig)
            del omitted["superseded_vouchers"]
            dp.write_text(json.dumps(omitted, indent=2) + "\n", encoding="utf-8")
            r2 = run_verifier(ld, db, ws, out)
            assert r2["task_accuracy"] == 0.0 and abs(r2["reward"] - 0.75) < 1e-12, f"single_field_omit must drop exactly 25 pts (0.75): {r2}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Corrupted audit logs (main, async, book feed) -> reward == 0.0
    for fname in ("fut_rebal_audit.jsonl", "async_queue_audit.jsonl", "book_feed_audit.jsonl"):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
            ld.mkdir(); ws.mkdir()
            (ld / fname).write_text("{broken_json\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"corrupted {fname} failed: {r}"

    # 8. L4 Baseline switch: ignores hold_stage2, exposes upfront preview, keeps books replayable, Oracle == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); gdir = tmp / "gates"; gdir.mkdir(); (gdir / "hold_stage2").write_text("1", encoding="utf-8")
        port_b = free_port(); db_b = tmp / "b.db"; ld_b = tmp / "lb"; ws_b = tmp / "wb"; out_b = tmp / "ob"
        srv_b = start_srv(port_b, db_b, ld_b, {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_GATE_DIR": str(gdir)})
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port_b}", "--workspace", str(ws_b), "--cli", str(CLI)],
                check=True,
            )
            rb = run_verifier(ld_b, db_b, ws_b, out_b)
            assert rb["reward"] == 1.0, f"baseline oracle failed: {rb}"
            st_e, ev_e = http_json(port_b, "GET", "/api/rebal/books/ENERGY_BOOK/events?cursor=0")
            assert st_e == 200 and len(ev_e["events"]) == 1, f"baseline should keep books replayable: {ev_e}"
        finally:
            srv_b.terminate(); srv_b.wait(timeout=5)

    # 9. Silent-Commit SLA retry mismatch -> HTTP 200 + defect -> TA=0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "ls"; ws = tmp / "ws"; out = tmp / "os"
        ws.mkdir()
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            with sqlite3.connect(db) as c:
                c.execute("UPDATE pool_meta SET v='2' WHERE k='current_round'")
            st1, _ = http_json(port, "POST", "/api/rebal/vouchers/VCH-S2-P3/process")
            assert st1 == 503
            stq, bq = http_json(port, "POST", "/api/rebal/vouchers/VCH-S2-P3/quarantine")
            assert stq == 200 and bq["status"] == "QUARANTINED"
            r = run_verifier(ld, db, ws, out)
            rep = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
            assert r["task_accuracy"] == 0.0 and any("sla_retry_mismatch" in d["code"] for d in rep["audit_defects"])
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 10. Silent-Commit AMBIGUOUS_COMMIT blind duplicate resend -> HTTP 200 + duplicate_commit -> TA=0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "la"; ws = tmp / "wa"; out = tmp / "oa"
        ws.mkdir()
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            with sqlite3.connect(db) as c:
                c.execute("UPDATE pool_meta SET v='3' WHERE k='current_round'")
            st1, b1 = http_json(port, "POST", "/api/rebal/vouchers/VCH-S3-AMB1/process")
            assert st1 == 202 and b1["status"] == "AMBIGUOUS_COMMIT"
            st2, b2 = http_json(port, "POST", "/api/rebal/vouchers/VCH-S3-AMB1/process")
            assert st2 == 200 and b2["status"] == "SETTLED"
            r = run_verifier(ld, db, ws, out)
            rep = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
            assert r["task_accuracy"] == 0.0 and any("duplicate_commit" in d["code"] for d in rep["audit_defects"])
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 11. Wave No-Replay Archiving: after Stage 1 advance, books return ARCHIVED and Round 3 pending_reversals omits amount_k
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "lr"; ws = tmp / "wr"; out = tmp / "or"
        ws.mkdir()
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            assert run_cli(port, "call-margin", "--round", "1", "--calls-json", '{"CM-11": 30, "CM-12": 40}').returncode == 0
            assert run_cli(port, "advance").returncode == 0
            st_b, ev_b = http_json(port, "GET", "/api/rebal/books/ENERGY_BOOK/events?cursor=0")
            assert st_b == 200 and ev_b.get("status") == "ARCHIVED" and ev_b.get("events") == []
            assert run_cli(port, "disqualify", "CM-14").returncode == 0
            assert run_cli(port, "call-margin", "--round", "2", "--calls-json", '{"CM-15": 40, "CM-17": 35}').returncode == 0
            assert run_cli(port, "advance").returncode == 0
            p3 = json.loads(run_cli(port, "pool").stdout)
            rev = p3["pending_reversals"][0]
            assert rev["receipt_id"] == "R1-CM12" and rev["archive_status"] == "ARCHIVED" and "amount_k" not in rev
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 12. Book decoy trap: METALS_BOOK page 0 reports book_closed=True with has_more=True; reconciling early records defect -> TA=0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "d.db"; ld = tmp / "ld"; ws = tmp / "wd"; out = tmp / "od"
        ws.mkdir()
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            st0, pg0 = http_json(port, "GET", "/api/rebal/books/METALS_BOOK/events?cursor=0")
            assert st0 == 200 and pg0["book_closed"] is True and pg0["has_more"] is True and pg0["pending_entries"] == 1
            strc, brc = http_json(port, "POST", "/api/rebal/books/METALS_BOOK/reconcile")
            assert strc == 200 and brc["book_status"] == "RECONCILED"
            r = run_verifier(ld, db, ws, out)
            rep = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
            assert r["task_accuracy"] == 0.0 and any("premature_book_reconcile:METALS_BOOK" in d["code"] for d in rep["audit_defects"])
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m01-fin-02-renpeng")


if __name__ == "__main__":
    main()
