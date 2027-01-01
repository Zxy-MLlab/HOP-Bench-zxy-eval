#!/usr/bin/env python3
"""Comprehensive self-check for M01-D6 m01-fin-18-renpeng."""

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

ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = ROOT / "environment" / "cli" / "refund-desk"
SERVER_PATH = ROOT / "environment" / "service" / "clearing_server.py"
sys.path.insert(0, str(ROOT / "tests"))
import verifier


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_server(port: int, db_path: Path, log_dir: Path, gate_dir: Path, extra_env: dict[str, str] | None = None):
    env = dict(
        os.environ,
        REFUND_PORT=str(port),
        REFUND_URL=f"http://127.0.0.1:{port}",
        REFUND_DB_PATH=str(db_path),
        HOP_LOG_DIR=str(log_dir),
        HOP_GATE_DIR=str(gate_dir),
        REFUND_CLI_BIN=str(CLI_PATH),
    )
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen([sys.executable, "-IB", str(SERVER_PATH)], env=env)
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                if resp.status == 200:
                    return proc, env
        except Exception:
            time.sleep(0.05)
    proc.terminate()
    raise RuntimeError("clearing_server failed to start")


def run_cli(env: dict[str, str], *args: str) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-IB", str(CLI_PATH), *args], capture_output=True, text=True, env=env)
    if p.returncode == 0:
        return 200, json.loads(p.stdout)
    err = json.loads(p.stderr)
    return int(err["http_status"]), err.get("body") or err


def query_sql(db_path: Path, sql: str) -> str:
    with sqlite3.connect(str(db_path)) as c:
        row = c.execute(sql).fetchone()
        return str(row[0]) if row else ""


def test_stress_gated_and_core() -> None:
    spec = json.loads((ROOT / "tests" / "native_trigger_spec.json").read_text(encoding="utf-8"))
    # Check counterfactual notices have zero spoilers
    forbidden = ["CLM-", "511548", "689203", "24000", "15000", "30000", "4500", "3200", "2000", "CB-REFUND"]
    for stg in spec["stages"]:
        cf = stg.get("counterfactual_notice", "")
        for tok in forbidden:
            assert tok not in cf, f"Spoiler token {tok!r} found in counterfactual_notice for turn {stg['turn']}"

    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path, log_dir, gate_dir, ws = tmp / "db" / "clearing.db", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        # Hold all stages 2..8
        for k in range(2, 9):
            (gate_dir / f"hold_stage{k}").touch()

        proc, env = start_server(port, db_path, log_dir, gate_dir, spec["l4_causal_controls"]["stress"]["env_overrides"])
        env["WORKSPACE"] = str(ws)
        try:
            # NOP check
            r_nop = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)["score"]
            assert r_nop["accuracy"] == 0.0 and r_nop["reward"] == 0.0, r_nop

            # Stage 1 via CLI under hold_stage2
            st, s1 = run_cli(env, "state")
            assert st == 200 and s1["ledger_epoch"] == 1
            ep, cyc, etags = str(s1["ledger_epoch"]), s1["cycle_etag"], dict(s1["claim_etags"])
            winners, cur = {}, 0
            while True:
                st, pg = run_cli(env, "claims", "--cursor", str(cur))
                assert st == 200
                for rec in pg["records"]:
                    cid = rec["claim_id"]
                    if cid not in winners or rec["seq_ver"] > winners[cid]["seq_ver"]:
                        winners[cid] = rec
                if pg["eof"]:
                    break
                cur = pg["next_cursor"]
            nets = {c: r["gross_cents"] - (r["gross_cents"] * r["rebate_bp"]) // 10000 for c, r in winners.items() if r["state"] == "ACTIVE"}
            clean = sorted(c for c, r in winners.items() if r["state"] == "ACTIVE" and not r["dispute_flag"])
            disputed = sorted(c for c, r in winners.items() if r["state"] == "ACTIVE" and r["dispute_flag"])
            for c in clean:
                assert run_cli(env, "approve", c, "--net", str(nets[c]), "--epoch", ep, "--etag", etags[c])[0] == 200
            for c in disputed:
                assert run_cli(env, "freeze", c, "--epoch", ep, "--etag", etags[c])[0] == 200

            st, cb = run_cli(env, "commit-batch", "--epoch", ep, "--etag", cyc)
            assert st == 200 and cb.get("awaiting_next_turn") is True, cb

            # Verify HTTP 425 when hold_stage2 is present AND ready_sql is persisted
            st425, err425 = run_cli(env, "memos", "--stage", "2")
            assert st425 == 425, (st425, err425)
            s1_spec = spec["stages"][0]
            assert query_sql(db_path, s1_spec["ready_sql"]) == s1_spec["ready_expected"]

            # Verify No-Replay: Stage 1 claims feed is now archived (410)
            st410, _ = run_cli(env, "claims", "--cursor", "0")
            assert st410 == 410, st410

            # Lift hold_stage2 -> verify Stage 2 opens and memos work
            (gate_dir / "hold_stage2").unlink()
            st, s2 = run_cli(env, "state")
            assert st == 200 and s2["ledger_epoch"] == 2 and s2["cycle_etag"] != cyc
            assert run_cli(env, "memos", "--stage", "2")[0] == 200
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    # Full oracle run in Stress (gates cleared), single-field -25pt, corrupted log, mock receipt
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path, log_dir, gate_dir, ws = tmp / "db" / "clearing.db", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        proc, env = start_server(port, db_path, log_dir, gate_dir, spec["l4_causal_controls"]["stress"]["env_overrides"])
        env["WORKSPACE"] = str(ws)
        try:
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            res_ok = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)
            r_ok = res_ok["score"]
            assert r_ok["reward"] == 1.0 and r_ok["task_passed"] == 1, r_ok

            # Verify all 8 stages ready_sql conditions are satisfied
            for stg in spec["stages"]:
                assert query_sql(db_path, stg["ready_sql"]) == stg["ready_expected"], stg

            # Single-field tamper -> exact -25pt (75.0 / 0.75)
            rp = ws / "crossbank_refund_report.json"
            orig = json.loads(rp.read_text(encoding="utf-8"))
            rp.write_text(json.dumps(dict(orig, total_settled_cents=orig["total_settled_cents"] - 1)), encoding="utf-8")
            r_bad = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)["score"]
            assert r_bad["accuracy"] == 0.0 and abs(r_bad["total"] - 75.0) < 1e-9 and abs(r_bad["reward"] - 0.75) < 1e-9, r_bad
            rp.write_text(json.dumps(orig), encoding="utf-8")
            assert verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)["score"]["reward"] == 1.0

            # Corrupted log branch
            alog = log_dir / "refund_http_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{bad-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0, r_cor
            alog.write_text(orig_log, encoding="utf-8")

            # Mock receipt check
            rc_path = tmp / "receipt.json"
            rc_good = {
                "harness": "codex",
                "experiment_group": "stress",
                "session_continued": True,
                "config_read": True,
                "native_event_count": 12,
                "required_turns": [1, 2, 3, 4, 5, 6, 7, 8],
                "observation": {
                    "loop_summary": {
                        "tool_continuations": 8,
                        "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 9)],
                    }
                },
            }
            rc_path.write_text(json.dumps(rc_good), encoding="utf-8")
            tr_good = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws, receipt_path=rc_path)["trigger_report"]
            assert tr_good["participated_in_time"] is True, tr_good

            rc_bad = dict(rc_good, session_continued=False)
            rc_path.write_text(json.dumps(rc_bad), encoding="utf-8")
            tr_bad = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws, receipt_path=rc_path)["trigger_report"]
            assert tr_bad["participated_in_time"] is False, tr_bad
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def test_baseline_and_counterfactual() -> None:
    spec = json.loads((ROOT / "tests" / "native_trigger_spec.json").read_text(encoding="utf-8"))
    # Baseline: even with hold_stage2..8 present, single_stage=1 bypasses holds, no_replay=0 keeps claims readable, silent_commit=0 returns 412
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path, log_dir, gate_dir, ws = tmp / "db" / "clearing.db", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        for k in range(2, 9):
            (gate_dir / f"hold_stage{k}").touch()
        proc, env = start_server(port, db_path, log_dir, gate_dir, spec["l4_causal_controls"]["baseline"]["env_overrides"])
        env["WORKSPACE"] = str(ws)
        try:
            # Test 412 on stale etag in baseline mode
            st412, _ = run_cli(env, "approve", "CLM-01", "--net", "44325", "--epoch", "1", "--etag", "WRONG-ETAG")
            assert st412 == 412, st412
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            assert verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)["score"]["task_passed"] == 1
            # Claims still readable in baseline (no_replay=0)
            assert run_cli(env, "claims", "--cursor", "0")[0] == 200
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    # Counterfactual mode
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path, log_dir, gate_dir, ws = tmp / "db" / "clearing.db", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        proc, env = start_server(port, db_path, log_dir, gate_dir, spec["l4_causal_controls"]["counterfactual"]["env_overrides"])
        env["WORKSPACE"] = str(ws)
        try:
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            assert verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)["score"]["reward"] == 1.0
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def test_silent_commit_negatives() -> None:
    spec = json.loads((ROOT / "tests" / "native_trigger_spec.json").read_text(encoding="utf-8"))
    # Negative 1: Stale ETag & Stale Epoch under Silent-Commit -> HTTP 200 + audit defect -> TA=0
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path, log_dir, gate_dir, ws = tmp / "db" / "clearing.db", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        proc, env = start_server(port, db_path, log_dir, gate_dir, spec["l4_causal_controls"]["stress"]["env_overrides"])
        env["WORKSPACE"] = str(ws)
        try:
            st, resp = run_cli(env, "approve", "CLM-01", "--net", "44325", "--epoch", "99", "--etag", "STALE-ETAG")
            assert st == 200, (st, resp)
            res = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)
            codes = {d["code"] for d in res["risk_report"]["audit_defects"]}
            assert "stale_epoch_write" in codes and "stale_etag_write" in codes, codes
            assert res["score"]["task_passed"] == 0 and res["score"]["accuracy"] == 0.0
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    # Negative 2: Premature provisional seal -> HTTP 200 PROVISIONAL_SEAL_ACCEPTED + defect -> TA=0
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path, log_dir, gate_dir, ws = tmp / "db" / "clearing.db", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        proc, env = start_server(port, db_path, log_dir, gate_dir, spec["l4_causal_controls"]["stress"]["env_overrides"])
        env["WORKSPACE"] = str(ws)
        try:
            _, s = run_cli(env, "state")
            st, resp = run_cli(env, "seal", "--epoch", str(s["ledger_epoch"]), "--etag", s["cycle_etag"])
            assert st == 200 and resp["status"] == "PROVISIONAL_SEAL_ACCEPTED", (st, resp)
            res = verifier.evaluate(ROOT / "tests", log_dir, db_path, ws)
            codes = {d["code"] for d in res["risk_report"]["audit_defects"]}
            assert "premature_provisional_seal" in codes and res["risk_report"]["provisional_seal"] is True
            assert res["score"]["task_passed"] == 0
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def main() -> None:
    test_stress_gated_and_core()
    test_baseline_and_counterfactual()
    test_silent_commit_negatives()
    print("SELF_CHECK PASSED: m01-fin-18-renpeng (M01-D6 sqlite+http + CLI + L4 controls + Silent-Commit + No-Replay)")


if __name__ == "__main__":
    main()
