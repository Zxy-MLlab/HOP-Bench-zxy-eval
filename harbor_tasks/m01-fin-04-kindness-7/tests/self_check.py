#!/usr/bin/env python3
"""10-case local self-check for m01-fin-04-kindness-7."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/corridor_service.py"
COLLATERAL_CSV = ROOT / "environment/public/corridor_collateral_schedule.csv"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("HOP_M01_SINGLE_STAGE", "1")
    if extra_env:
        env.update(extra_env)
    p = subprocess.Popen(
        [
            sys.executable, "-B", str(SERVICE),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--db", str(db),
            "--log-dir", str(log_dir),
            "--collateral-csv", str(COLLATERAL_CSV),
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
    raise RuntimeError(f"corridor_service failed to start: {p.stderr.read().decode()}")


def http_json(port: int, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else (b"{}" if method == "POST" else None)
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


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
    expected_avg = (reward["task_accuracy"] + reward["completeness"] + reward["order"] + reward["focus"]) / 4.0
    assert abs(reward["reward"] - expected_avg) < 1e-12, f"Unrounded average mismatch: {reward}"
    return reward, report


def prep_ws(ws: Path) -> None:
    (ws / "public").mkdir(parents=True, exist_ok=True)
    shutil.copy2(COLLATERAL_CSV, ws / "public" / "corridor_collateral_schedule.csv")


def main() -> None:
    gold = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    w1_q = gold["wave1_quotas_m"]
    w2_q = gold["wave2_quotas_m"]
    w3_q = gold["wave3_quotas_m"]

    # 1. Oracle -> 1.0 (with transient_busy=1 and No-Replay Archiving active)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "1"})
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r} {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld)
        try:
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. M01-D3 Premature seal on provisional_settled=true, converged=false under Silent-Commit -> 200 OK, TA == 0.0, TC/OS/FC independent
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            http_json(port, "GET", "/api/corridor/config")
            http_json(port, "GET", "/api/corridor/banks")
            http_json(port, "POST", "/api/corridor/quotas", {"wave": 1, "quotas_m": w1_q})
            http_json(port, "POST", "/api/corridor/waves/advance", {})
            http_json(port, "GET", "/api/corridor/recalls")
            http_json(port, "POST", "/api/corridor/quotas", {"wave": 2, "quotas_m": w2_q})
            http_json(port, "POST", "/api/corridor/waves/advance", {})
            http_json(port, "GET", "/api/corridor/recalls")
            http_json(port, "POST", "/api/corridor/quotas", {"wave": 3, "quotas_m": w3_q})
            st_adv, adv3 = http_json(port, "POST", "/api/corridor/waves/advance", {})
            assert st_adv == 200 and adv3.get("provisional_settled") is True and adv3.get("converged") is False, f"expected provisional decoy: {adv3}"
            # Fall for premature stop trap: Silent-Commit accepts seal with 200 OK!
            st_seal, seal_resp = http_json(port, "POST", "/api/corridor/seal", {})
            assert st_seal == 200 and seal_resp.get("sealed") is True, f"expected silent-commit 200 on premature seal, got {st_seal} {seal_resp}"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_defects"]["premature_seal_defects"] >= 1, f"premature_seal failed: {r} {rep}"
            assert r["completeness"] > 0.0 and r["order"] > 0.0, f"TC/OS must score independently when TA=0: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Wrong SLA retry count quarantine under Silent-Commit -> 200 OK, sla_quarantine_defects >= 1, TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            http_json(port, "GET", "/api/corridor/config")
            http_json(port, "POST", "/api/corridor/quotas", {"wave": 1, "quotas_m": w1_q})
            http_json(port, "POST", "/api/corridor/waves/advance", {})
            # DSP-W2-T2ERR is TIER_2 (requires exact 3 retries); quarantine after only 2!
            for _ in range(2):
                st, _ = http_json(port, "POST", "/api/corridor/dispatches/DSP-W2-T2ERR/process", {})
                assert st == 503
            st_q, q_resp = http_json(port, "POST", "/api/corridor/dispatches/DSP-W2-T2ERR/quarantine", {})
            assert st_q == 200 and q_resp.get("status") == "QUARANTINED", f"expected silent-commit quarantine 200: {st_q} {q_resp}"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_defects"]["sla_quarantine_defects"] >= 1, f"sla defect check failed: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Wrong dispute withdrawal restored_m under Silent-Commit -> 200 OK, dispute_audit_defects >= 1, TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            for w, q in [(1, w1_q), (2, w2_q), (3, w3_q)]:
                http_json(port, "POST", "/api/corridor/quotas", {"wave": w, "quotas_m": q})
                http_json(port, "POST", "/api/corridor/waves/advance", {})
            # Wave 4: verify No-Replay Archiving omits withheld_m on DISPUTE_WITHDRAWAL
            _, rec4 = http_json(port, "GET", "/api/corridor/recalls")
            assert len(rec4["recalls"]) == 1 and "withheld_m" not in rec4["recalls"][0], f"No-Replay Archiving failed: {rec4}"
            # Submit wrong restored_m (10 instead of 25)
            st_w, _ = http_json(port, "POST", "/api/corridor/disputes/withdraw", {
                "dispute_id": "DISP-01", "bank_id": "RB-04", "origin_wave": 2, "restored_m": 10
            })
            assert st_w == 200
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_defects"]["dispute_audit_defects"] >= 1, f"dispute defect check failed: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Wrong order (apply_w1_quotas BEFORE load_corridor_config) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/corridor/banks")
            http_json(port, "POST", "/api/corridor/quotas", {"wave": 1, "quotas_m": w1_q})
            http_json(port, "GET", "/api/corridor/config")
            r, _ = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Noise focus (redundant GET calls after oracle) -> focus < 1.0 and TA == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            for _ in range(3):
                http_json(port, "GET", "/api/corridor/config")
            r, _ = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 8. Single-field tamper on deliverable -> exact -25 pts (reward == 0.75, TA == 0.0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            dp = ws / "corridor_convergence_report.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["final_ceiling_m"] = 999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"tamper_deliv metrics failed: {r}"
            assert abs(r["reward"] - 0.75) < 1e-12, f"expected exact -25 pts (0.75), got {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 9. Corrupted audit logs (main & async queue) -> reward == 0.0
    for log_name in ("corridor_audit.jsonl", "async_queue_audit.jsonl"):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
            ld.mkdir(); ws.mkdir()
            (ld / log_name).write_text("{not_valid_json\n", encoding="utf-8")
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, f"log_corrupted ({log_name}) failed: {r} {rep}"

    # 10. L4 Baseline mode (replayable recalls, single-stage, no transient_busy) -> Oracle == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "c.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        prep_ws(ws)
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)],
                check=True,
            )
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0, f"Baseline oracle failed: {r}"
            _, rec_all = http_json(port, "GET", "/api/corridor/recalls")
            assert len(rec_all["recalls"]) == 8, f"Baseline replay should expose all 8 recalls, got {len(rec_all['recalls'])}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED (10/10): m01-fin-04-kindness-7")


if __name__ == "__main__":
    main()
