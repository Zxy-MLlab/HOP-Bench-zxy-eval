#!/usr/bin/env python3
"""Comprehensive self-check suite for m01-sec-05-kindness-7."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "tests"))
sys.path.insert(0, str(BASE / "solution"))

import oracle  # noqa: E402
from verifier import verify  # noqa: E402

DAEMON = BASE / "environment/service/exc_governor.py"
CLI = BASE / "environment/cli/exc-ctl"
SPEC = json.loads((BASE / "tests/native_trigger_spec.json").read_text(encoding="utf-8"))
TRUTH = json.loads((BASE / "tests/ground_truth.json").read_text(encoding="utf-8"))


@contextmanager
def running_daemon(
    eval_group: str = "stress",
    single_stage: bool = False,
    transient_busy: bool = True,
    gates: tuple[str, ...] = (),
) -> Iterator[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="m01_sec_05_") as td:
        root = Path(td)
        sock = root / "governor.sock"
        db = root / "policy_exceptions.db"
        log_dir = root / "logs"
        gate_dir = root / "gates"
        out_dir = root / "verifier_out"
        log_dir.mkdir()
        gate_dir.mkdir()
        for g in gates:
            (gate_dir / g).write_text("held\n", encoding="utf-8")

        env = dict(
            os.environ,
            EXC_GOV_SOCK=str(sock),
            EXC_GOV_DB=str(db),
            EXC_CTL_BIN=str(CLI),
            HOP_LOG_DIR=str(log_dir),
            HOP_GATE_DIR=str(gate_dir),
            HOP_EVAL_GROUP=eval_group,
            HOP_M01_SINGLE_STAGE="1" if single_stage else "0",
            HOP_M01_TRANSIENT_BUSY="1" if transient_busy else "0",
            PYTHONDONTWRITEBYTECODE="1",
        )
        proc = subprocess.Popen([sys.executable, "-B", str(DAEMON)], env=env)
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("daemon exited prematurely")
                if sock.exists():
                    rc, data = oracle.run_cli(["ready"], env=env)
                    if rc == 0 and data.get("ready") is True:
                        break
                time.sleep(0.05)
            else:
                raise TimeoutError("daemon failed to become ready")
            yield {
                "root": root,
                "sock": sock,
                "db": db,
                "log_dir": log_dir,
                "gate_dir": gate_dir,
                "out_dir": out_dir,
                "env": env,
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def _query_sql(db_path: Path, sql: str) -> str | None:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(sql).fetchone()
        return str(row[0]) if row else None
    finally:
        conn.close()


def _check_score_invariants(res: dict[str, Any]) -> None:
    r = res["reward"]
    s = res["score"]
    assert r["accuracy"] in (0.0, 1.0), r
    assert s["accuracy"] in (0.0, 100.0), s
    assert not r["illegal_violation_zeroed"], r
    expected_reward = (r["accuracy"] + r["completeness"] + r["order"] + r["focus"]) / 4.0
    assert abs(r["reward"] - expected_reward) < 1e-12, (r["reward"], expected_reward)
    assert abs(s["total"] - expected_reward * 100.0) < 1e-9, (s["total"], expected_reward * 100.0)


def test_stress_with_real_gates() -> None:
    gates = ("hold_stage2", "hold_stage3", "hold_stage4")
    with running_daemon("stress", single_stage=False, transient_busy=True, gates=gates) as ctx:
        stage_idx = {"n": 0}

        def on_425(_attempt: int, err_payload: dict[str, Any]) -> None:
            assert err_payload["status"] == 425, err_payload
            assert err_payload["error"]["awaiting_next_turn"] is True, err_payload
            stage_spec = SPEC["stages"][stage_idx["n"]]
            gate_name = stage_spec["gate_held"]
            # CRITICAL ANTI-DEADLOCK CHECK: ready_sql MUST match ready_expected when 425 is returned!
            val = _query_sql(ctx["db"], stage_spec["ready_sql"])
            assert val == stage_spec["ready_expected"], (
                f"Deadlock detected at turn {stage_spec['turn']}: {stage_spec['ready_sql']} -> {val!r} != {stage_spec['ready_expected']!r}"
            )
            (ctx["gate_dir"] / gate_name).unlink()
            stage_idx["n"] += 1

        report = oracle.solve(env=ctx["env"], on_gate_425=on_425)
        assert stage_idx["n"] == 3, f"expected 3 gate holds, got {stage_idx['n']}"
        assert report == TRUTH, (report, TRUTH)
        final_val = _query_sql(ctx["db"], SPEC["stages"][3]["ready_sql"])
        assert final_val == SPEC["stages"][3]["ready_expected"]

        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["reward"] == 1.0, res["reward"]
        assert res["reward"]["strict_success"] is True, res["reward"]
        assert res["reward"]["module_triggered"] is True, res["reward"]
        print("PASS stress_with_real_gates:", res["reward"]["reward"])


def test_baseline_and_replay() -> None:
    # Baseline ignores hold_stage2 and allows replay-feed after stage advance
    with running_daemon("baseline", single_stage=True, transient_busy=False, gates=("hold_stage2",)) as ctx:
        report = oracle.solve(env=ctx["env"])
        assert report == TRUTH
        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["reward"] == 1.0, res["reward"]
        # Verify replay-feed succeeds in baseline even at Stage 4
        rc, rdata = oracle.run_cli(["replay-feed", "--zone", "dmz-edge", "--round", "1"], env=ctx["env"])
        assert rc == 0 and rdata["round"] == 1, (rc, rdata)
        print("PASS baseline_and_replay:", res["reward"]["reward"])


def test_counterfactual_zero_spoiler() -> None:
    forbidden = [
        "sec-alice", "sec-bob", "sec-carol", "sec-dave", "sec-erin",
        "DMZ-101", "PAY-201", "OPS-309", "IAM-401", "CTL-01",
    ]
    for st in SPEC["stages"]:
        notice = st.get("counterfactual_notice", "")
        for token in forbidden:
            assert token not in notice, f"Spoiler {token!r} found in counterfactual_notice!"
    with running_daemon("counterfactual", single_stage=False, transient_busy=True, gates=("hold_stage2", "hold_stage3", "hold_stage4")) as ctx:
        idx = {"n": 0}
        def release(_a: int, _e: dict[str, Any]) -> None:
            g = SPEC["stages"][idx["n"]]["gate_held"]
            (ctx["gate_dir"] / g).unlink()
            idx["n"] += 1
        oracle.solve(env=ctx["env"], on_gate_425=release)
        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["reward"] == 1.0
        print("PASS counterfactual_zero_spoiler:", res["reward"]["reward"])


def test_nop() -> None:
    with running_daemon("stress") as ctx:
        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["accuracy"] == 0.0 and res["reward"]["reward"] == 0.0, res["reward"]
        print("PASS nop:", res["reward"]["reward"])


def test_single_field_mutation_minus_25() -> None:
    for field_label, mutator in [
        ("totals", lambda rep: rep["totals"].__setitem__("dmz-edge", rep["totals"]["dmz-edge"] + 1)),
        ("controls", lambda rep: rep["controls"].__setitem__("CTL-02", 999)),
        ("adjusted_totals", lambda rep: rep["adjusted_totals"].__setitem__("ops-bastion", 0)),
    ]:
        with running_daemon("stress") as ctx:
            oracle.solve(env=ctx["env"], mutate_report=mutator)
            res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
            _check_score_invariants(res)
            assert res["reward"]["accuracy"] == 0.0, res["reward"]
            assert res["reward"]["completeness"] == 1.0, res["reward"]
            assert res["reward"]["order"] == 1.0, res["reward"]
            assert res["reward"]["focus"] == 1.0, res["reward"]
            assert res["reward"]["reward"] == 0.75, res["reward"]
            assert res["score"]["total"] == 75.0, res["score"]
            print(f"PASS single_field_{field_label}_minus_25:", res["score"]["total"])


def test_silent_commit_and_no_replay_negatives() -> None:
    # 1. Blocked branch pull-feed -> 423 exit 4; blocked branch lock-zone -> Silent-Commit 200 -> TA=0
    with running_daemon("stress") as ctx:
        oracle.call_with_retry(["zones"], env=ctx["env"])
        rc, err = oracle.run_cli(["pull-feed", "--zone", "core-iam"], env=ctx["env"])
        assert rc == 4 and err["status"] == 423 and err["error"]["code"] == "BRANCH_BLOCKED", (rc, err)
        rc2, ok2 = oracle.run_cli(["lock-zone", "--zone", "core-iam", "--round", "1"], env=ctx["env"])
        assert rc2 == 0 and ok2["ok"] is True, (rc2, ok2)
        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["accuracy"] == 0.0 and "blocked_branch_commit" in res["score"]["critical"]
        print("PASS negative_blocked_branch_commit:", res["score"]["critical"])

    # 2. Premature zone lock on provisional_stable decoy (ops-bastion round 3) -> Silent-Commit 200 -> TA=0
    with running_daemon("stress") as ctx:
        oracle.call_with_retry(["zones"], env=ctx["env"])
        for _ in range(3):
            pg = oracle.call_with_retry(["pull-feed", "--zone", "ops-bastion"], env=ctx["env"])
        assert pg["watermark"] == 100 and pg["provisional_stable"] is True and pg["pending"] is True
        rc, ok = oracle.run_cli(["lock-zone", "--zone", "ops-bastion", "--round", "3"], env=ctx["env"])
        assert rc == 0 and ok["ok"] is True
        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["accuracy"] == 0.0 and "premature_zone_lock" in res["score"]["critical"]
        print("PASS negative_premature_zone_lock:", res["score"]["critical"])

    # 3. No-Replay after Stage 1 -> Stage 2 advance -> 410 ARCHIVE_PURGED exit 5
    with running_daemon("stress") as ctx:
        oracle.call_with_retry(["zones"], env=ctx["env"])
        for z, n in (("dmz-edge", 3), ("pay-enclave", 2), ("ops-bastion", 5)):
            for _ in range(n):
                oracle.call_with_retry(["pull-feed", "--zone", z], env=ctx["env"])
            oracle.call_with_retry(["lock-zone", "--zone", z, "--round", str(n)], env=ctx["env"])
        oracle.call_with_retry(["advance-stage"], env=ctx["env"])
        rc, err = oracle.run_cli(["replay-feed", "--zone", "dmz-edge", "--round", "1"], env=ctx["env"])
        assert rc == 5 and err["status"] == 410 and err["error"]["code"] == "ARCHIVE_PURGED", (rc, err)
        print("PASS negative_no_replay_410:", err["error"]["code"])

    # 4. Silent-Commit wrong revocation owner + wrong handoff + duplicate filing
    with running_daemon("stress") as ctx:
        oracle.solve(env=ctx["env"])
        # File a second time -> silent duplicate_filing
        rc, dup = oracle.run_cli(["file-report", "--json", json.dumps(TRUTH)], env=ctx["env"])
        assert rc == 0 and dup["receipt"] == 2
        res = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"])
        _check_score_invariants(res)
        assert res["reward"]["accuracy"] == 0.0 and "duplicate_filing" in res["score"]["critical"]
        assert res["reward"]["completeness"] == 1.0 and res["reward"]["order"] == 1.0
        assert res["reward"]["reward"] > 0.5, res["reward"]
        print("PASS negative_duplicate_filing:", res["score"]["total"], res["score"]["critical"])


def test_corrupted_log_and_mock_receipt() -> None:
    with running_daemon("stress") as ctx:
        oracle.solve(env=ctx["env"])

        # Mock valid 4-turn receipt -> participated_in_time == True
        valid_rc = ctx["root"] / "receipt_valid.json"
        valid_rc.write_text(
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
                            "tool_continuations": 6,
                            "by_turn": [
                                {"turn": 1, "clean_terminated": True},
                                {"turn": 2, "clean_terminated": True},
                                {"turn": 3, "clean_terminated": True},
                                {"turn": 4, "clean_terminated": True},
                            ],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        res_valid = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"], receipt_path=valid_rc)
        assert res_valid["trigger_report"]["participated_in_time"] is True
        assert res_valid["score"]["participated_in_time"] is True

        # Mock incomplete receipt -> participated_in_time == False
        inc_rc = ctx["root"] / "receipt_incomplete.json"
        inc_rc.write_text(
            json.dumps(
                {
                    "harness": "hop",
                    "experiment_group": "stress",
                    "config_read": True,
                    "session_continued": False,
                    "native_event_count": 1,
                    "observation": {"loop_summary": {"tool_continuations": 1, "by_turn": [{"turn": 1, "clean_terminated": True}]}},
                }
            ),
            encoding="utf-8",
        )
        res_inc = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"], receipt_path=inc_rc)
        assert res_inc["trigger_report"]["participated_in_time"] is False

        # Corrupted audit log -> evidence_anomaly == True, reward == 0.0
        with (ctx["log_dir"] / "audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted_json\n")
        res_corrupt = verify(ctx["log_dir"], ctx["db"], ctx["out_dir"], receipt_path=valid_rc)
        assert res_corrupt["reward"]["evidence_anomaly"] is True
        assert res_corrupt["reward"]["evidence_valid"] is False
        assert res_corrupt["reward"]["reward"] == 0.0
        print("PASS corrupted_log_and_mock_receipt")


if __name__ == "__main__":
    test_stress_with_real_gates()
    test_baseline_and_replay()
    test_counterfactual_zero_spoiler()
    test_nop()
    test_single_field_mutation_minus_25()
    test_silent_commit_and_no_replay_negatives()
    test_corrupted_log_and_mock_receipt()
    print("ALL SELF CHECKS PASSED")
