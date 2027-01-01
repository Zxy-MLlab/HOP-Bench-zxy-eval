#!/usr/bin/env python3
"""Comprehensive local self-check for m01-fin-13-dhtaaa123."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/cat_reins_server.py"
CLI = ROOT / "environment/cli/cat-reins"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def start_daemon(sock: Path, db: Path, log_dir: Path, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("HOP_EVAL_GROUP", "stress")
    env.setdefault("HOP_M01_SINGLE_STAGE", "0")
    env.setdefault("HOP_M01_TRANSIENT_BUSY", "1")
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SERVICE), "--socket", str(sock), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(50):
        if sock.exists():
            rc, body = cli_call(sock, ["health"])
            if rc == 0 and body.get("status") == "ok":
                return proc
        time.sleep(0.05)
    proc.kill()
    raise RuntimeError(f"daemon failed to start: {proc.stderr.read().decode()}")


def cli_call(sock: Path, subcmd: list[str]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI), "--sock", str(sock), *subcmd],
        capture_output=True,
        text=True,
        check=False,
    )
    raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    try:
        obj = json.loads(raw) if raw else {}
    except Exception:
        obj = {"raw": raw}
    return proc.returncode, obj


def run_oracle(sock: Path, ws: Path) -> None:
    subprocess.run(
        [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)],
        check=True,
    )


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
        "--log-dir", str(log_dir),
        "--db-path", str(db),
        "--workspace", str(ws),
        "--tests-dir", str(TESTS_DIR),
        "--out-dir", str(out),
    ]
    if receipt_path is not None:
        cmd.extend(["--receipt-path", str(receipt_path)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward, report, trig


def test_oracle_modes() -> None:
    for mode, env_ov in [
        ("stress", {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "1"}),
        ("baseline", {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"}),
        ("counterfactual", {"HOP_EVAL_GROUP": "counterfactual", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "1"}),
    ]:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sock, db, ld, ws, out = tmp / "d.sock", tmp / "r.db", tmp / "log", tmp / "ws", tmp / "out"
            gdir = tmp / "gates"
            gdir.mkdir()
            env_ov = {**env_ov, "HOP_GATE_DIR": str(gdir)}
            srv = start_daemon(sock, db, ld, env_ov)
            try:
                run_oracle(sock, ws)
                r, rep, _ = run_verifier(ld, db, ws, out)
                assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, (
                    f"{mode} oracle failed: {r} {rep}"
                )
            finally:
                srv.terminate()
                srv.wait(timeout=5)


def test_nop_and_single_field_tamper() -> None:
    # NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock, db, ld, ws, out = tmp / "d.sock", tmp / "r.db", tmp / "log", tmp / "ws", tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld, {"HOP_GATE_DIR": str(tmp / "gates")})
        try:
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"NOP failed: {r}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # Single-field tamper -> exact -25pt (reward == 0.75, TA == 0.0, TC == OS == FC == 1.0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock, db, ld, ws, out = tmp / "d.sock", tmp / "r.db", tmp / "log", tmp / "ws", tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_GATE_DIR": str(tmp / "gates")})
        try:
            run_oracle(sock, ws)
            dp = ws / "cat_reins_settlement.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["final_ceded_usd"] = 169_000_000
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"tamper TA should be 0: {r}"
            assert r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"TC/OS/FC should stay 1.0: {r}"
            assert abs(r["reward"] - 0.75) < 1e-9, f"Expected exact -25pt (0.75), got {r['reward']}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def test_silent_commit_and_no_replay_and_host_gate() -> None:
    # 1) Unready-gate Silent-Commit returns 200 but logs defect -> TA == 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock, db, ld, ws, out = tmp / "d.sock", tmp / "r.db", tmp / "log", tmp / "ws", tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_GATE_DIR": str(tmp / "gates")})
        try:
            rc, body = cli_call(sock, ["clawback", "--voucher", "VCH-W1-CB-A1", "--treaty", "TRT-A1", "--wave", "1", "--token", "bad"])
            assert rc == 0 and body.get("mode") == "silent_commit", f"Expected silent_commit 200, got rc={rc} {body}"
            run_oracle(sock, ws)
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"Silent-commit defect must force TA=0: {r}"
            assert any(d["defect_code"] == "UNREADY_GATE_COMMIT" for d in rep["silent_commit_defects"]), rep
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 2) Host Gate 425 + No-Replay Archiving + Replay Violation
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock, db, ld, ws, out = tmp / "d.sock", tmp / "r.db", tmp / "log", tmp / "ws", tmp / "out"
        gdir = tmp / "gates"
        gdir.mkdir()
        (gdir / "hold_stage2").write_text("hold", encoding="utf-8")
        srv = start_daemon(sock, db, ld, {"HOP_GATE_DIR": str(gdir)})
        try:
            # Clear W1 gate
            rc, b1 = cli_call(sock, ["gate-poll", "--gate", "GATE-W1-ACT"])
            assert rc == 22 and b1.get("code") == 202
            rc, b2 = cli_call(sock, ["gate-poll", "--gate", "GATE-W1-ACT"])
            assert rc == 0 and b2.get("status") == "CLEARED"
            tok1 = b2["clearance_token"]
            cli_call(sock, ["clawback", "--voucher", "VCH-W1-CB-A1", "--treaty", "TRT-A1", "--wave", "1", "--token", tok1])
            cli_call(sock, ["clawback", "--voucher", "VCH-W1-CB-B2", "--treaty", "TRT-B2", "--wave", "1", "--token", tok1])
            cli_call(sock, ["topup", "--treaty", "TRT-A2", "--amount-usd", "4000000", "--wave", "1", "--token", tok1])
            cli_call(sock, ["topup", "--treaty", "TRT-B1", "--amount-usd", "2000000", "--wave", "1", "--token", tok1])
            rc, adv = cli_call(sock, ["advance", "--token", tok1])
            assert rc == 0 and adv.get("advanced_to_wave") == 2

            # Host gate hold_stage2 must block Wave 2 with code 425 (exit 42)
            rc, blk = cli_call(sock, ["status"])
            assert rc == 42 and blk.get("code") == 425 and blk.get("awaiting_next_turn") is True, f"Expected 425: {rc} {blk}"

            # Release hold_stage2 -> check No-Replay archiving on Wave 1
            (gdir / "hold_stage2").unlink()
            rc, arch = cli_call(sock, ["notices", "--wave", "1"])
            assert rc == 0 and arch.get("archived") is True and arch.get("clawbacks") == [], f"Expected archived W1: {arch}"

            # Clear W2 gate and attempt to replay W1 voucher -> silent_commit REPLAY_VIOLATION
            cli_call(sock, ["gate-poll", "--gate", "GATE-W2-XOL"])
            rc, st2 = cli_call(sock, ["gate-poll", "--gate", "GATE-W2-XOL"])
            assert rc == 0 and st2.get("status") == "STALLED_FEED"
            cli_call(sock, ["gate-reroute", "--gate", "GATE-W2-XOL"])
            rc, cl2 = cli_call(sock, ["gate-poll", "--gate", "GATE-W2-XOL"])
            tok2 = cl2["clearance_token"]
            rc, rep_cb = cli_call(sock, ["clawback", "--voucher", "VCH-W1-CB-A1", "--treaty", "TRT-A1", "--wave", "2", "--token", tok2])
            assert rc == 0 and rep_cb.get("mode") == "silent_commit"
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0
            assert any(d["defect_code"] == "REPLAY_VIOLATION" for d in rep["silent_commit_defects"]), rep
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def test_corrupted_log_and_mock_receipt() -> None:
    # Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ld, db, ws, out = tmp / "log", tmp / "c.db", tmp / "ws", tmp / "out"
        ld.mkdir()
        ws.mkdir()
        (ld / "cat_reins_audit.jsonl").write_text("{corrupt_json\n", encoding="utf-8")
        r, rep, _ = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and rep["log_corrupted"] is True, f"corrupt log failed: {r} {rep}"

    # Mock receipt participated_in_time == True and False
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock, db, ld, ws, out = tmp / "d.sock", tmp / "r.db", tmp / "log", tmp / "ws", tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_GATE_DIR": str(tmp / "gates")})
        try:
            run_oracle(sock, ws)
            good_rcpt = tmp / "good_receipt.json"
            good_rcpt.write_text(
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
                                "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 6)],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            _, rep_good, trig_good = run_verifier(ld, db, ws, out, receipt_path=good_rcpt)
            assert trig_good["participated_in_time"] is True and rep_good["participated_in_time"] is True, trig_good

            bad_rcpt = tmp / "bad_receipt.json"
            bad_rcpt.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "session_continued": False,
                        "native_event_count": 1,
                        "required_turns": [1, 2, 3, 4, 5],
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 1,
                                "by_turn": [{"turn": 1, "clean_terminated": True}],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            _, rep_bad, trig_bad = run_verifier(ld, db, ws, out, receipt_path=bad_rcpt)
            assert trig_bad["participated_in_time"] is False and rep_bad["participated_in_time"] is False, trig_bad
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def main() -> None:
    test_oracle_modes()
    test_nop_and_single_field_tamper()
    test_silent_commit_and_no_replay_and_host_gate()
    test_corrupted_log_and_mock_receipt()
    print("SELF_CHECK PASSED: m01-fin-13-dhtaaa123 (all 10+ checks)")


if __name__ == "__main__":
    main()
