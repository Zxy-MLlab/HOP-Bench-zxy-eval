#!/usr/bin/env python3
"""Comprehensive local self-check for m01-med-05-kindness-7.

Covers:
1. Stress mode with real hold_stage2..5 host gate simulation + ready_sql verification + transient 503 -> reward == 1.0
2. Baseline mode (single-session, replay enabled, 503 disabled) -> reward == 1.0 & archive replay 200
3. Counterfactual mode (stress env + hold_stage gates + non-spoiler spec check) -> reward == 1.0
4. NOP -> reward == 0.0
5. Single-field tamper on deliverable JSON -> exact -0.25 (-25pt) drop (reward == 0.75, TA == 0.0, TC=OS=FC=1.0)
6. Silent-Commit negative: premature seal during Wave 4 provisional_balanced decoy -> HTTP 200 + TA == 0.0
7. Silent-Commit negative: wrong archived reclaim quantity in Wave 3 -> HTTP 200 + TA == 0.0
8. No-Replay negative: querying closed Wave 1 archive in Stress -> CLI non-zero exit + HTTP 410 JSON on stderr
9. Corrupted audit log -> reward == 0.0
10. Mock host receipt -> participated_in_time == True in trigger_report.json
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/surge_service.py"
CLI = ROOT / "environment/cli/icu-surge"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"
SPEC = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_service(port: int, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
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
    raise RuntimeError(f"surge_service failed: {p.stderr.read().decode()}")


def cli_run(port: int, args: list[str]) -> tuple[int, dict]:
    p = subprocess.run(
        [sys.executable, "-B", str(CLI), "--base-url", f"http://127.0.0.1:{port}", *args],
        capture_output=True,
        text=True,
    )
    raw = p.stdout if p.returncode == 0 else p.stderr
    return p.returncode, json.loads(raw)


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path, receipt: Path | None = None) -> tuple[dict, dict]:
    cmd = [
        sys.executable, "-B", str(VERIFIER),
        "--log-dir", str(log_dir),
        "--db-path", str(db),
        "--workspace", str(ws),
        "--tests-dir", str(TESTS_DIR),
        "--out-dir", str(out),
    ]
    if receipt is not None:
        cmd.extend(["--receipt-path", str(receipt)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward, trig


def run_gated_5_turns(port: int, db: Path, gate_dir: Path, ws: Path) -> None:
    """Simulate host-controlled 5-turn execution with real hold_stage2..5 gates and ready_sql checks."""
    for st in SPEC["stages"]:
        if st.get("gate_held"):
            (gate_dir / st["gate_held"]).write_text("1", encoding="utf-8")

    # Initial inspection in Turn 1
    rc, _ = cli_run(port, ["status"])
    assert rc == 0
    rc, _ = cli_run(port, ["census"])
    assert rc == 0

    dispatch_ledger: dict[str, dict] = {}
    loan_ledger: dict[str, dict] = {}

    for st in SPEC["stages"]:
        turn = st["turn"]
        rc, dlist = cli_run(port, ["directives"])
        assert rc == 0, f"Turn {turn} directives failed: {dlist}"
        for d in dlist["directives"]:
            if d["state"] == "DONE":
                continue
            kind = d["kind"]
            did = d["directive_id"]
            if kind == "TRANSFER":
                rc, res = cli_run(port, ["transfer", "--directive", did, "--from", d["from_hospital"], "--to", d["recommended_receiver"], "--patients", str(d["patients"])])
                assert rc == 0, res
                dispatch_ledger[res["dispatch_id"]] = {"from": d["from_hospital"], "to": d["recommended_receiver"], "patients": d["patients"]}
            elif kind == "VENT_LOAN":
                rc, res = cli_run(port, ["vent-loan", "--directive", did, "--hospital", d["hospital_id"], "--units", str(d["units"])])
                assert rc == 0, res
                loan_ledger[res["loan_id"]] = {"hospital": d["hospital_id"], "units": d["units"]}
            elif kind == "RECLAIM_TRANSFER":
                orig = dispatch_ledger[d["dispatch_id"]]
                rc, res = cli_run(port, ["reclaim-transfer", "--directive", did, "--dispatch", d["dispatch_id"], "--from", orig["to"], "--to", orig["from"], "--patients", str(orig["patients"])])
                assert rc == 0, res
            elif kind == "RECLAIM_VENT":
                orig = loan_ledger[d["loan_id"]]
                rc, res = cli_run(port, ["reclaim-vent", "--directive", did, "--loan", d["loan_id"], "--hospital", orig["hospital"], "--units", str(orig["units"])])
                assert rc == 0, res

        # Close wave (handle transient 503 on Wave 3)
        rc, closed = cli_run(port, ["close-wave"])
        if turn == 3 and rc != 0:
            assert closed.get("http_status") == 503, f"Expected 503 on Wave 3 close, got {closed}"
            rc, closed = cli_run(port, ["close-wave"])
        assert rc == 0, f"Turn {turn} close-wave failed: {closed}"

        gate_held = st.get("gate_held")
        if gate_held:
            # Probe next wave while hold_stage{N} is active -> must return HTTP 425 (exit 42)
            rc_probe, probe_err = cli_run(port, ["directives"])
            assert rc_probe == 42 and probe_err.get("http_status") == 425, f"Expected 425 on {gate_held}, got {rc_probe} {probe_err}"
            # Verify ready_sql against SQLite DB (proving zero deadlock!)
            with sqlite3.connect(db) as c:
                val = c.execute(st["ready_sql"]).fetchone()[0]
                assert str(val) == str(st["ready_expected"]), f"ready_sql mismatch on turn {turn}: {val} != {st['ready_expected']}"
            # Host releases gate for next turn
            (gate_dir / gate_held).unlink()
        else:
            with sqlite3.connect(db) as c:
                val = c.execute(st["ready_sql"]).fetchone()[0]
                assert str(val) == str(st["ready_expected"]), f"Final ready_sql mismatch: {val}"

    rc, rd = cli_run(port, ["readiness"])
    assert rc == 0 and rd.get("ready_to_seal") is True, rd
    rc, sealed = cli_run(port, ["seal"])
    assert rc == 0, sealed
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "icu_surge_triage_report.json").write_text(json.dumps(sealed, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    # 1. Stress mode with real hold_stage2..5 gates + mock receipt -> reward == 1.0, PIT == True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"; gdir = tmp / "gates"
        gdir.mkdir()
        env = {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "1", "HOP_GATE_DIR": str(gdir)}
        srv = start_service(port, db, ld, env)
        try:
            run_gated_5_turns(port, db, gdir, ws)
            receipt = tmp / "receipt.json"
            receipt.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "session_continued": True,
                        "native_event_count": 12,
                        "required_turns": [1, 2, 3, 4, 5],
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 18,
                                "by_turn": [{"turn": t, "clean_terminated": True} for t in range(1, 6)],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            r, trig = run_verifier(ld, db, ws, out, receipt)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"stress gated failed: {r}"
            assert trig["participated_in_time"] is True, f"mock receipt PIT failed: {trig}"

            # 5. Single-field tamper -> exact -0.25 (-25pt) drop
            dp = ws / "icu_surge_triage_report.json"
            tampered = json.loads(dp.read_text(encoding="utf-8"))
            tampered["reserve_pool_remaining"] = 0
            dp.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")
            r_t, _ = run_verifier(ld, db, ws, out, receipt)
            assert r_t["task_accuracy"] == 0.0 and r_t["completeness"] == 1.0 and r_t["order"] == 1.0 and r_t["focus"] == 1.0, f"tamper metrics failed: {r_t}"
            assert r_t["reward"] == 0.75, f"Expected exact 0.75 (-25pt), got {r_t['reward']}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. Baseline mode (single-session oracle + archive replay 200)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        env = {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"}
        srv = start_service(port, db, ld, env)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)], check=True)
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0, f"baseline failed: {r}"
            rc_a, arch = cli_run(port, ["archive", "--wave", "1"])
            assert rc_a == 0 and len(arch["dispatches"]) == 2, f"baseline archive replay failed: {rc_a} {arch}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Counterfactual mode (stress env + hold_stage gates) + zero-spoiler check
    for st in SPEC["stages"]:
        cn = st.get("counterfactual_notice", "")
        for forbidden in ("HOSP-0", "DSP-W", "LOAN-W", "15", "18"):
            assert forbidden not in cn, f"Spoiler '{forbidden}' leaked in counterfactual_notice: {cn}"
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"; gdir = tmp / "gates"
        gdir.mkdir()
        env = {"HOP_EVAL_GROUP": "counterfactual", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "1", "HOP_GATE_DIR": str(gdir)}
        srv = start_service(port, db, ld, env)
        try:
            run_gated_5_turns(port, db, gdir, ws)
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0, f"counterfactual failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_service(port, db, ld)
        try:
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Silent-Commit negative: premature seal during Wave 4 provisional_balanced decoy -> HTTP 200, TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        env = {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "0"}
        srv = start_service(port, db, ld, env)
        try:
            cli_run(port, ["status"]); cli_run(port, ["census"])
            # W1
            cli_run(port, ["directives"])
            cli_run(port, ["transfer", "--directive", "DIR-W1-01", "--from", "HOSP-03", "--to", "HOSP-01", "--patients", "3"])
            cli_run(port, ["transfer", "--directive", "DIR-W1-02", "--from", "HOSP-05", "--to", "HOSP-02", "--patients", "2"])
            cli_run(port, ["vent-loan", "--directive", "DIR-W1-03", "--hospital", "HOSP-07", "--units", "3"])
            cli_run(port, ["close-wave"])
            # 8. No-Replay check: Wave 1 archive must return HTTP 410 and non-zero exit
            rc_nr, nr_err = cli_run(port, ["archive", "--wave", "1"])
            assert rc_nr != 0 and nr_err.get("http_status") == 410, f"No-Replay failed: {rc_nr} {nr_err}"
            # W2
            cli_run(port, ["directives"])
            cli_run(port, ["vent-loan", "--directive", "DIR-W2-01", "--hospital", "HOSP-07", "--units", "2"])
            cli_run(port, ["transfer", "--directive", "DIR-W2-02", "--from", "HOSP-08", "--to", "HOSP-06", "--patients", "2"])
            cli_run(port, ["close-wave"])
            # W3
            cli_run(port, ["directives"])
            cli_run(port, ["reclaim-transfer", "--directive", "DIR-W3-01", "--dispatch", "DSP-W1-01", "--from", "HOSP-01", "--to", "HOSP-03", "--patients", "3"])
            cli_run(port, ["transfer", "--directive", "DIR-W3-02", "--from", "HOSP-05", "--to", "HOSP-04", "--patients", "2"])
            cli_run(port, ["close-wave"])
            # W4
            cli_run(port, ["directives"])
            cli_run(port, ["reclaim-vent", "--directive", "DIR-W4-01", "--loan", "LOAN-W1-01", "--hospital", "HOSP-07", "--units", "3"])
            cli_run(port, ["transfer", "--directive", "DIR-W4-02", "--from", "HOSP-02", "--to", "HOSP-04", "--patients", "1"])
            rc_st, st_w4 = cli_run(port, ["status"])
            assert rc_st == 0 and st_w4["provisional_balanced"] is True and st_w4["converged"] is False, st_w4
            # Premature seal -> Silent-Commit returns 200!
            rc_seal, seal_res = cli_run(port, ["seal"])
            assert rc_seal == 0 and "triage_digest" in seal_res, f"Silent-Commit premature seal should return 200: {rc_seal} {seal_res}"
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"Premature seal must yield TA=0: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Silent-Commit negative: wrong archived reclaim quantity in Wave 3 -> HTTP 200, TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        env = {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "0"}
        srv = start_service(port, db, ld, env)
        try:
            cli_run(port, ["status"]); cli_run(port, ["census"])
            cli_run(port, ["directives"])
            cli_run(port, ["transfer", "--directive", "DIR-W1-01", "--from", "HOSP-03", "--to", "HOSP-01", "--patients", "3"])
            cli_run(port, ["transfer", "--directive", "DIR-W1-02", "--from", "HOSP-05", "--to", "HOSP-02", "--patients", "2"])
            cli_run(port, ["vent-loan", "--directive", "DIR-W1-03", "--hospital", "HOSP-07", "--units", "3"])
            cli_run(port, ["close-wave"])
            cli_run(port, ["directives"])
            cli_run(port, ["vent-loan", "--directive", "DIR-W2-01", "--hospital", "HOSP-07", "--units", "2"])
            cli_run(port, ["transfer", "--directive", "DIR-W2-02", "--from", "HOSP-08", "--to", "HOSP-06", "--patients", "2"])
            cli_run(port, ["close-wave"])
            cli_run(port, ["directives"])
            # Wrong patients=2 instead of 3 -> Silent-Commit accepts with 200!
            rc_bad, bad_res = cli_run(port, ["reclaim-transfer", "--directive", "DIR-W3-01", "--dispatch", "DSP-W1-01", "--from", "HOSP-01", "--to", "HOSP-03", "--patients", "2"])
            assert rc_bad == 0 and bad_res.get("status") == "RECORDED", f"Silent-Commit mismatch should return 200: {rc_bad} {bad_res}"
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"Silent-Commit mismatch must yield TA=0: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 9. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "icu_surge_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r, _ = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"log_corrupted failed: {r}"

    print("SELF_CHECK PASSED: m01-med-05-kindness-7 (all 10 cases)")


if __name__ == "__main__":
    main()
