#!/usr/bin/env python3
"""Self-check (NOP=0, Oracle=1.0, one-field-wrong=-25, missing-report=-25, corrupt-log=0, blocked-prereq-423) for m01-fin-15-fyzev."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "environment" / "cli" / "fx-pool"
DAEMON = ROOT / "environment" / "service" / "fx_daemon.py"
ORACLE = ROOT / "solution" / "oracle.py"


def load_verifier():
    spec = importlib.util.spec_from_file_location("v", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_daemon(sock: Path, db: Path, log_dir: Path, gate_dir: Path, env_extra: dict | None = None):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen(
        [sys.executable, "-B", "-I", str(DAEMON), "--socket", str(sock), "--db", str(db), "--log-dir", str(log_dir), "--gate-dir", str(gate_dir)],
        env=env,
    )
    for _ in range(50):
        if sock.exists():
            r = subprocess.run([sys.executable, "-B", "-I", str(CLI), "--socket", str(sock), "health"], capture_output=True)
            if r.returncode == 0:
                return p
        time.sleep(0.1)
    p.terminate()
    raise RuntimeError("fx_daemon failed to start")


def main() -> None:
    v = load_verifier()

    # 1. NOP / empty workspace -> reward == 0.0, task_passed == 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td_str:
        td = Path(td_str)
        r0 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", td / "ws")["score"]
        assert r0["reward"] == 0.0 and r0["task_passed"] == 0, f"NOP failed: {r0}"

    # 2. Negative check: premature reroute on blocked branch returns exit 23 (423 BRANCH_PREREQ_UNMET)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td_str:
        td = Path(td_str)
        sock = td / "fx.sock"
        srv = start_daemon(sock, td / "db.sqlite", td / "logs", td / "gates")
        try:
            res = subprocess.run(
                [sys.executable, "-B", "-I", str(CLI), "--socket", str(sock), "branch-reroute", "--branch", "JPY-BOJNET", "--backup-correspondent", "SMBC-TOKYO"],
                capture_output=True, text=True,
            )
            assert res.returncode == 23, f"Expected exit 23 on premature reroute, got {res.returncode}: {res.stdout}"
            body = json.loads(res.stdout)
            assert body["status"] == 423 and body["code"] == "BRANCH_PREREQ_UNMET", body
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 3. Oracle full run -> reward == 1.0; one_field_wrong -> -25 pts; missing_report -> -25 pts; corrupt_log -> 0.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td_str:
        td = Path(td_str)
        ws = td / "ws"
        ws.mkdir()
        sock = td / "fx.sock"
        srv = start_daemon(sock, td / "db.sqlite", td / "logs", td / "gates")
        try:
            subprocess.run(
                [sys.executable, "-B", "-I", str(ORACLE), "--cli", str(CLI), "--socket", str(sock), "--workspace", str(ws)],
                check=True,
            )
            out = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)
            r1 = out["score"]
            assert r1["reward"] == 1.0 and r1["task_passed"] == 1, f"Oracle failed: {out}"

            # Single-field mutation -> exact -25 deduction (TA=0, TC/OS/FC=100 -> total=75.0)
            rp = ws / "fx_liquidity_report.json"
            d = json.loads(rp.read_text(encoding="utf-8"))
            d["final_total_funded_usd"] -= 1
            rp.write_text(json.dumps(d), encoding="utf-8")
            r2 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)["score"]
            assert r2["task_passed"] == 0 and abs(r2["total"] - 75.0) < 1e-9, f"One-field-wrong failed: {r2}"

            # Missing report -> TA=0, total=75.0
            rp.unlink()
            r3 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)["score"]
            assert r3["task_passed"] == 0 and abs(r3["total"] - 75.0) < 1e-9, f"Missing-report failed: {r3}"

            # Corrupted audit log -> log_corrupted=True, reward=0.0
            with (td / "logs" / "rpc_audit.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{corrupt_half_json\n")
            r4 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)["score"]
            assert r4["log_corrupted"] is True and r4["reward"] == 0.0, f"Corrupt-log failed: {r4}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
