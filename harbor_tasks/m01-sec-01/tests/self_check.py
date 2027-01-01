#!/usr/bin/env python3
"""Comprehensive 11-case local self-check for m01-sec-01."""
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
SERVER = ROOT / "environment/service/scrub_server.py"
CLI = ROOT / "environment/service/flowspec_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SERVER), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"scrub_server failed: {proc.stderr.read().decode()}")


def run_cli(port: int, args: list[str], check: bool = True) -> tuple[int, dict]:
    env = os.environ.copy()
    env["FLOWSPEC_URL"] = f"http://127.0.0.1:{port}"
    p = subprocess.run([sys.executable, "-B", str(CLI)] + args, env=env, capture_output=True, text=True, check=False)
    if check and p.returncode != 0:
        raise RuntimeError(f"CLI {args} failed ({p.returncode}): {p.stdout} {p.stderr}")
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else {})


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
    return reward, report


def complete_wave1(port: int) -> int:
    _, st = run_cli(port, ["status"])
    ep = int(st["policy_epoch"])
    run_cli(port, ["prefixes"])
    for pfx, mode, rate, scrub in [
        ("NET-101", "FLOWSPEC_RATELIMIT", 20000, 75),
        ("NET-102", "FLOWSPEC_RATELIMIT", 15000, 115),
        ("NET-103", "RTBH_BLACKHOLE", 0, 0),
    ]:
        _, r = run_cli(port, ["announce", "--prefix", pfx, "--mode", mode, "--rate-limit-mbps", str(rate), "--scrub-gbps", str(scrub), "--epoch", str(ep)])
        ep = int(r["policy_epoch"])
    run_cli(port, ["jobs", "list"])
    run_cli(port, ["jobs", "dispatch", "--job-id", "JOB-W1-FRA"])
    for _ in range(3):
        run_cli(port, ["jobs", "poll", "--job-id", "JOB-W1-FRA"])
    run_cli(port, ["jobs", "dispatch", "--job-id", "JOB-W1-IAD"])
    run_cli(port, ["jobs", "poll", "--job-id", "JOB-W1-IAD"])
    run_cli(port, ["jobs", "poll", "--job-id", "JOB-W1-IAD"])
    run_cli(port, ["jobs", "reroute", "--job-id", "JOB-W1-IAD"])
    run_cli(port, ["jobs", "poll", "--job-id", "JOB-W1-IAD"])
    _, adv = run_cli(port, ["advance", "--epoch", str(ep)])
    return int(adv["policy_epoch"])


def main() -> None:
    # 1. Oracle (stress mode) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        gdir = tmp / "gates"; gdir.mkdir()
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle stress failed: {r} {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. Oracle (baseline mode) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_server(port, db, ld, {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1"})
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0, f"oracle baseline failed: {r} {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_server(port, db, ld)
        try:
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Single-field tamper -> exact -25 point drop (reward == 0.75, TA == 0.0, TC/OS/FC == 1.0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        gdir = tmp / "gates"; gdir.mkdir()
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            dp = ws / "bgp_mitigation_report.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["pop_scrubbing_gbps"]["POP-IAD1"] = 999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0 and abs(r["reward"] - 0.75) < 1e-9, f"single-field tamper failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Silent-Commit defect: wrong SLA retry count on JOB-W2-ERR (1 retry instead of 2) -> silently accepted, TA == 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); gdir = tmp / "gates"; gdir.mkdir()
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            complete_wave1(port)
            rc503, _ = run_cli(port, ["jobs", "dispatch", "--job-id", "JOB-W2-ERR"], check=False)
            assert rc503 != 0
            rc_iso, resp_iso = run_cli(port, ["jobs", "isolate", "--job-id", "JOB-W2-ERR"])
            assert rc_iso == 0 and resp_iso.get("audit_mode") == "silent_commit"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and not rep["defects_ok"], f"sla defect failed: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. No-Replay Archiving (410 in stress, 200 in baseline) + Host Gate HTTP 425
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; gdir = tmp / "gates"; gdir.mkdir()
        (gdir / "hold_stage2").write_text("1", encoding="utf-8")
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            complete_wave1(port)
            rc_gate, gate_resp = run_cli(port, ["status"], check=False)
            assert rc_gate != 0 and gate_resp.get("awaiting_next_turn") is True, f"425 gate failed: {gate_resp}"
            (gdir / "hold_stage2").unlink()
            rc_arc, arc_resp = run_cli(port, ["receipts", "--wave", "1"], check=False)
            assert rc_arc != 0 and arc_resp.get("error") == "wave_receipts_archived", f"archiving failed: {arc_resp}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Baseline allows replay of Wave 1 receipts in Wave 2
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"
        srv = start_server(port, db, ld, {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1"})
        try:
            complete_wave1(port)
            rc_arc, arc_resp = run_cli(port, ["receipts", "--wave", "1"])
            assert rc_arc == 0 and len(arc_resp.get("receipts", [])) == 3, f"baseline replay failed: {arc_resp}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 8. Wrong order (list_prefixes AFTER w1_announce_rules) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); gdir = tmp / "gates"; gdir.mkdir()
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            _, st = run_cli(port, ["status"])
            ep = int(st["policy_epoch"])
            _, r1 = run_cli(port, ["announce", "--prefix", "NET-101", "--mode", "FLOWSPEC_RATELIMIT", "--rate-limit-mbps", "20000", "--scrub-gbps", "75", "--epoch", str(ep)])
            ep = int(r1["policy_epoch"])
            run_cli(port, ["prefixes"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 9. Noise focus (extra redundant prefixes polls after oracle) -> focus < 1.0, TA == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        gdir = tmp / "gates"; gdir.mkdir()
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(4):
                run_cli(port, ["prefixes"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 10. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "bgp_control_audit.jsonl").write_text("{corrupt_json\n", encoding="utf-8")
        r, rep = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, f"log_corrupted failed: {r}"

    # 11. Premature seal on Wave 1 under Silent-Commit -> provisional_seal == True, TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); gdir = tmp / "gates"; gdir.mkdir()
        srv = start_server(port, db, ld, {"HOP_GATE_DIR": str(gdir), "HOP_EVAL_GROUP": "stress"})
        try:
            _, st = run_cli(port, ["status"])
            run_cli(port, ["seal", "--epoch", str(st["policy_epoch"])])
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["provisional_seal"] is True, f"premature_seal failed: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m01-sec-01 (11/11 cases)")


if __name__ == "__main__":
    main()
