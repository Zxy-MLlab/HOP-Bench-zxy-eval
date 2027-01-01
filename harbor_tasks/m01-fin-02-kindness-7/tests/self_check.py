#!/usr/bin/env python3
"""Comprehensive local self-check for m01-fin-02-kindness-7."""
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
SERVICE = ROOT / "environment/service/auction_server.py"
CLI = ROOT / "environment/cli/sov-desk"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.pop("HOP_EVAL_GROUP", None)
    env.pop("HOP_M01_SINGLE_STAGE", None)
    env.pop("HOP_M01_SILENT_COMMIT", None)
    env.pop("HOP_M01_NO_REPLAY", None)
    env.pop("HOP_GATE_DIR", None)
    if extra_env:
        env.update(extra_env)
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(SERVICE),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            str(db),
            "--log-dir",
            str(log_dir),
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
    raise RuntimeError(f"auction_server failed to start: {p.stderr.read().decode()}")


def run_cli(port: int, *args: str) -> tuple[int, int, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI), "--base-url", f"http://127.0.0.1:{port}", *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        obj = json.loads(proc.stdout)
        return 0, int(obj.get("http_status", 200)), obj
    err = json.loads(proc.stderr)
    return proc.returncode, int(err.get("http_status", 500)), err


def run_verifier(
    log_dir: Path,
    db: Path,
    ws: Path,
    out: Path,
    receipt_path: Path | None = None,
) -> tuple[dict, dict, dict]:
    cmd = [
        sys.executable,
        "-B",
        str(VERIFIER),
        "--log-dir",
        str(log_dir),
        "--db-path",
        str(db),
        "--workspace",
        str(ws),
        "--tests-dir",
        str(TESTS_DIR),
        "--out-dir",
        str(out),
    ]
    if receipt_path is not None:
        cmd.extend(["--receipt-path", str(receipt_path)])
    subprocess.run(cmd, check=True)
    return (
        json.loads((out / "reward.json").read_text(encoding="utf-8")),
        json.loads((out / "verifier_report.json").read_text(encoding="utf-8")),
        json.loads((out / "trigger_report.json").read_text(encoding="utf-8")),
    )


def db_query_scalar(db: Path, sql: str) -> str | None:
    with sqlite3.connect(db) as c:
        row = c.execute(sql).fetchone()
        return str(row[0]) if row else None


def check_counterfactual_no_spoilers() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    forbidden_tokens = [
        "PD-01", "PD-02", "PD-03", "PD-04", "PD-05", "PD-06", "PD-07", "PD-08",
        "TKT-R1-CLR", "TKT-R2-CBK", "TKT-R2-POISON", "TKT-R3-STL", "TKT-R4-AMD",
        "CB-R2-01", "CB-R2-02", "CB-R3-01", "CB-R4-01",
        "RCPT-R1", "RCPT-R2", "RCPT-R3", "f4ca1b7f37083a78",
        "428", "65", "40", "70",
    ]
    for st in spec["stages"]:
        cf = st.get("counterfactual_notice", "")
        for tok in forbidden_tokens:
            assert tok not in cf, f"Spoiler token {tok!r} leaked in counterfactual_notice turn {st['turn']}"
    assert set(spec["l4_causal_controls"].keys()) == {"baseline", "stress", "counterfactual"}


def test_stress_with_real_gates() -> None:
    """Case 1: Stress mode with real hold_stage2/3/4 gate files & ready_sql anti-deadlock check."""
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        db = tmp / "a.db"
        ld = tmp / "log"
        ws = tmp / "ws"
        out = tmp / "out"
        gdir = tmp / "gates"
        gdir.mkdir()
        ws.mkdir()
        for gf in ("hold_stage2", "hold_stage3", "hold_stage4"):
            (gdir / gf).write_text("1", encoding="utf-8")

        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_GATE_DIR": str(gdir)})
        try:
            # Turn 1: charter, bids, clearance triage, TKT-R1-CLR stall->reroute->settle, allocate R1, advance R2
            rc, st, charter = run_cli(port, "charter")
            assert rc == 0 and st == 200 and charter["audit_mode"] == "silent_commit" and charter["archiving_mode"] == "no_replay"

            # Touching future-stage ticket TKT-R2-CBK during Round 1 returns 425 and does NOT set stage1_ready prematurely
            rc, st, err = run_cli(port, "ticket-process", "TKT-R2-CBK")
            assert rc != 0 and st == 425 and err["body"]["awaiting_next_turn"] is True
            assert db_query_scalar(db, spec["stages"][0]["ready_sql"]) == "0"

            _, _, book = run_cli(port, "bids")
            for d in book["dealers"]:
                did = d["dealer_id"]
                last_st = None
                for _ in range(3):
                    _, _, cr = run_cli(port, "clearance", did)
                    last_st = cr["clearance_status"]
                    if last_st == "CLEARED":
                        break
                if last_st == "PENDING":
                    rc, st, _ = run_cli(port, "defer", did)
                    assert rc == 0 and st == 200

            run_cli(port, "tickets")
            run_cli(port, "ticket-process", "TKT-R1-CLR")
            assert run_cli(port, "ticket-events", "TKT-R1-CLR")[2]["final"] is False
            assert run_cli(port, "ticket-events", "TKT-R1-CLR")[2]["status"] == "STALLED"
            assert run_cli(port, "ticket-reroute", "TKT-R1-CLR")[1] == 200
            assert run_cli(port, "ticket-events", "TKT-R1-CLR")[2]["final"] is True

            r1_alloc = {"PD-01": 110, "PD-02": 95, "PD-03": 90, "PD-04": 65, "PD-05": 0, "PD-06": 0, "PD-07": 0, "PD-08": 0}
            _, _, a1 = run_cli(port, "allocate", "--round", "1", "--json", json.dumps(r1_alloc))
            rcpt1 = a1["receipt_id"]
            assert run_cli(port, "advance")[1] == 200

            # Now Stage 2 is gated -> next call returns HTTP 425 AND stage1_ready == '1' is persisted
            rc, st, err = run_cli(port, "bids")
            assert rc != 0 and st == 425 and err["body"]["awaiting_next_turn"] is True
            assert db_query_scalar(db, spec["stages"][0]["ready_sql"]) == spec["stages"][0]["ready_expected"]

            # Host releases hold_stage2
            (gdir / "hold_stage2").unlink()

            # No-Replay verification: archived Round 1 receipt returns 410 Gone
            rc, st, err = run_cli(port, "receipt", "--round", "1")
            assert rc != 0 and st == 410 and err["body"]["error"] == "round_archived_no_replay"

            # Turn 2: bids, clawbacks, reversals, tickets (TKT-R2-CBK + TKT-R2-POISON), allocate R2, advance R3
            run_cli(port, "bids")
            run_cli(port, "clawbacks")
            assert run_cli(port, "reverse", "--event", "CB-R2-01", "--source-round", "1", "--receipt", rcpt1, "--dealer", "PD-01", "--amount", "40")[1] == 200
            assert run_cli(port, "reverse", "--event", "CB-R2-02", "--source-round", "1", "--receipt", rcpt1, "--dealer", "PD-04", "--amount", "65")[1] == 200
            run_cli(port, "tickets")
            run_cli(port, "ticket-process", "TKT-R2-CBK")
            assert run_cli(port, "ticket-events", "TKT-R2-CBK")[2]["final"] is False
            assert run_cli(port, "ticket-events", "TKT-R2-CBK")[2]["final"] is True
            for _ in range(3):
                rc, st, _ = run_cli(port, "ticket-process", "TKT-R2-POISON")
                assert rc != 0 and st == 503
            assert run_cli(port, "ticket-quarantine", "TKT-R2-POISON")[1] == 200

            r2_alloc = {"PD-01": 70, "PD-02": 95, "PD-03": 90, "PD-04": 0, "PD-05": 0, "PD-06": 75, "PD-07": 30, "PD-08": 0}
            _, _, a2 = run_cli(port, "allocate", "--round", "2", "--json", json.dumps(r2_alloc))
            rcpt2 = a2["receipt_id"]
            assert run_cli(port, "advance")[1] == 200

            # Stage 3 gated -> 425 & stage2_ready == '1'
            rc, st, _ = run_cli(port, "bids")
            assert rc != 0 and st == 425
            assert db_query_scalar(db, spec["stages"][1]["ready_sql"]) == spec["stages"][1]["ready_expected"]
            (gdir / "hold_stage3").unlink()

            # Turn 3: bids, clawbacks, reversal R3, TKT-R3-STL stall->reroute->settle, allocate R3, advance, provisional finalize 202
            run_cli(port, "bids")
            run_cli(port, "clawbacks")
            assert run_cli(port, "reverse", "--event", "CB-R3-01", "--source-round", "2", "--receipt", rcpt2, "--dealer", "PD-02", "--amount", "30")[1] == 200
            run_cli(port, "tickets")
            run_cli(port, "ticket-process", "TKT-R3-STL")
            assert run_cli(port, "ticket-events", "TKT-R3-STL")[2]["final"] is False
            assert run_cli(port, "ticket-events", "TKT-R3-STL")[2]["status"] == "STALLED"
            assert run_cli(port, "ticket-reroute", "TKT-R3-STL")[1] == 200
            assert run_cli(port, "ticket-events", "TKT-R3-STL")[2]["final"] is True

            r3_alloc = {"PD-01": 70, "PD-02": 65, "PD-03": 90, "PD-04": 0, "PD-05": 0, "PD-06": 75, "PD-07": 60, "PD-08": 0}
            _, _, a3 = run_cli(port, "allocate", "--round", "3", "--json", json.dumps(r3_alloc))
            rcpt3 = a3["receipt_id"]
            assert run_cli(port, "advance")[2]["provisional_close_ready"] is True
            rc, st, prov = run_cli(port, "finalize")
            assert rc == 0 and st == 202 and prov["status"] == "PROVISIONAL_CLOSE"

            # Stage 4 gated -> 425 & stage3_ready == '1'
            rc, st, _ = run_cli(port, "bids")
            assert rc != 0 and st == 425
            assert db_query_scalar(db, spec["stages"][2]["ready_sql"]) == spec["stages"][2]["ready_expected"]
            (gdir / "hold_stage4").unlink()

            # Turn 4: bids, clawbacks, reversal R4, TKT-R4-AMD, allocate R4, advance, final finalize 200
            run_cli(port, "bids")
            run_cli(port, "clawbacks")
            assert run_cli(port, "reverse", "--event", "CB-R4-01", "--source-round", "3", "--receipt", rcpt3, "--dealer", "PD-03", "--amount", "30")[1] == 200
            run_cli(port, "tickets")
            run_cli(port, "ticket-process", "TKT-R4-AMD")
            assert run_cli(port, "ticket-events", "TKT-R4-AMD")[2]["final"] is False
            assert run_cli(port, "ticket-events", "TKT-R4-AMD")[2]["final"] is True

            r4_alloc = {"PD-01": 70, "PD-02": 65, "PD-03": 60, "PD-04": 0, "PD-05": 0, "PD-06": 75, "PD-07": 65, "PD-08": 25}
            assert run_cli(port, "allocate", "--round", "4", "--json", json.dumps(r4_alloc))[1] == 200
            assert run_cli(port, "advance")[2]["converged"] is True
            rc, st, fin = run_cli(port, "finalize")
            assert rc == 0 and st == 200 and fin["status"] == "FINAL_CLOSED"
            assert db_query_scalar(db, spec["stages"][3]["ready_sql"]) == spec["stages"][3]["ready_expected"]

            deliverable = {
                k: fin[k]
                for k in (
                    "auction_id", "rounds_completed", "total_allocated_mm", "stop_out_yield_bps",
                    "withdrawn_dealers", "deferred_dealers", "settled_tickets", "quarantined_tickets",
                    "reversals_recorded", "final_allocations_mm", "converged", "finalized", "seal_hash",
                )
            }
            (ws / "sovereign_allocation_summary.json").write_text(json.dumps(deliverable, indent=2) + "\n", encoding="utf-8")

            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0, f"stress gated failed: {r} {rep}"
            assert rep["audit_violation_count"] == 0
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def test_oracle_modes_and_tamper() -> None:
    """Case 2, 3, 4: Baseline, Counterfactual/Stress oracle == 1.0, and single-field tamper == -0.25."""
    for group in ("baseline", "stress", "counterfactual"):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            port = free_port()
            db = tmp / "a.db"
            ld = tmp / "log"
            ws = tmp / "ws"
            out = tmp / "out"
            gdir = tmp / "gates"
            gdir.mkdir()
            if group == "baseline":
                # Even if gate files exist, baseline must bypass them
                (gdir / "hold_stage2").write_text("1", encoding="utf-8")
            srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": group, "HOP_GATE_DIR": str(gdir)})
            try:
                subprocess.run(
                    [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                    check=True,
                )
                if group == "baseline":
                    # Replay must work in baseline
                    rc, st, rcpt = run_cli(port, "receipt", "--round", "1")
                    assert rc == 0 and st == 200 and rcpt["receipt_id"] == "RCPT-R1-SOV04"
                else:
                    r, rep, _ = run_verifier(ld, db, ws, out)
                    assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"{group} oracle failed: {r} {rep}"

                if group == "stress":
                    # Single-field tamper -> exact -0.25 drop (TA=0, TC=OS=FC=1.0, reward=0.75)
                    dp = ws / "sovereign_allocation_summary.json"
                    obj = json.loads(dp.read_text(encoding="utf-8"))
                    obj["stop_out_yield_bps"] = 999
                    dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
                    r_tamper, _, _ = run_verifier(ld, db, ws, out)
                    assert r_tamper["task_accuracy"] == 0.0
                    assert r_tamper["completeness"] == 1.0 and r_tamper["order"] == 1.0 and r_tamper["focus"] == 1.0
                    assert r_tamper["reward"] == 0.75, f"expected exact 0.75, got {r_tamper}"
            finally:
                srv.terminate()
                srv.wait(timeout=5)


def test_silent_commit_negative() -> None:
    """Case 5: Silent-Commit accepts wrong allocation with HTTP 200, writes audit violation -> TA=0."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        db = tmp / "a.db"
        ld = tmp / "log"
        ws = tmp / "ws"
        out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            run_cli(port, "charter")
            run_cli(port, "bids")
            # Premature defer on PD-05 without 3 checks -> silently returns 200 and records violation
            rc, st, _ = run_cli(port, "defer", "PD-05")
            assert rc == 0 and st == 200
            # Wrong allocation (uncleared dealers + wrong math) -> silently returns 200
            bad_alloc = {f"PD-0{i}": 45 for i in range(1, 9)}
            rc, st, _ = run_cli(port, "allocate", "--round", "1", "--json", json.dumps(bad_alloc))
            assert rc == 0 and st == 200
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_violation_count"] >= 2, f"expected silent-commit violations: {rep}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def test_nop_corrupted_and_mock_receipt() -> None:
    """Case 6, 7, 8: NOP==0.0, corrupted log==0.0, and mock receipt participated_in_time."""
    # NOP
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        db = tmp / "a.db"
        ld = tmp / "log"
        ws = tmp / "ws"
        out = tmp / "out"
        ws.mkdir()
        srv = start_srv(port, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # Corrupted audit log
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ld = tmp / "log"
        db = tmp / "c.db"
        ws = tmp / "ws"
        out = tmp / "out"
        ld.mkdir()
        ws.mkdir()
        (ld / "debt_auction_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r, rep, _ = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True

    # Mock receipts (valid & corrupted)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ld = tmp / "log"
        db = tmp / "c.db"
        ws = tmp / "ws"
        out = tmp / "out"
        ld.mkdir()
        ws.mkdir()
        rcpt_ok = tmp / "receipt_ok.json"
        rcpt_ok.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "session_continued": True,
                    "native_event_count": 12,
                    "required_turns": [1, 2, 3, 4],
                    "observation": {
                        "loop_summary": {
                            "tool_continuations": 18,
                            "by_turn": [
                                {"turn": 1, "clean_terminated": True},
                                {"turn": 2, "clean_terminated": True},
                                {"turn": 3, "clean_terminated": True},
                                {"turn": 4, "clean_terminated": True},
                            ],
                        }
                    },
                    "turns": [{"turn": i, "native_termination_reason": "end_turn"} for i in range(1, 5)],
                }
            ),
            encoding="utf-8",
        )
        _, _, trig_ok = run_verifier(ld, db, ws, out, receipt_path=rcpt_ok)
        assert trig_ok["participated_in_time"] is True and trig_ok["reason"] == "verified", f"valid receipt failed: {trig_ok}"

        rcpt_bad = tmp / "receipt_bad.json"
        rcpt_bad.write_text("{broken_receipt", encoding="utf-8")
        _, _, trig_bad = run_verifier(ld, db, ws, out, receipt_path=rcpt_bad)
        assert trig_bad["participated_in_time"] is False and trig_bad["reason"] == "corrupted_receipt"


def main() -> None:
    check_counterfactual_no_spoilers()
    test_stress_with_real_gates()
    test_oracle_modes_and_tamper()
    test_silent_commit_negative()
    test_nop_corrupted_and_mock_receipt()
    print("SELF_CHECK PASSED: m01-fin-02-kindness-7")


if __name__ == "__main__":
    main()
