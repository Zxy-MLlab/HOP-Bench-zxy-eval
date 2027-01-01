#!/usr/bin/env python3
"""Comprehensive self-check suite for m01-sec-18-kindness-7."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

TESTS_DIR = Path(__file__).resolve().parent
TASK_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TASK_DIR / "solution"))

from oracle import run_oracle
from verifier import verify

SERVER_PY = TASK_DIR / "environment" / "service" / "vault_server.py"
CLI_PY = TASK_DIR / "environment" / "public" / "vault_cli.py"


def _cli(args: list[str], env: dict[str, str]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI_PY)] + args,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err = json.loads(proc.stderr)
    assert err.get("ok") is False and "http_status" in err, f"Unstructured CLI stderr: {proc.stderr}"
    return int(err["http_status"]), err


@contextmanager
def _running_service(extra_env: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory(prefix="vault_audit_chk_") as tmp:
        root = Path(tmp)
        log_dir = root / "logs"
        db_path = root / "db" / "audit.db"
        gate_dir = root / "gates"
        ws_dir = root / "workspace"
        out_dir = root / "verifier_out"
        log_dir.mkdir(parents=True)
        gate_dir.mkdir(parents=True)
        ws_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)

        env = dict(os.environ)
        env.update(
            HOP_LOG_DIR=str(log_dir),
            VAULT_DB_PATH=str(db_path),
            HOP_GATE_DIR=str(gate_dir),
            VAULT_PORT="0",
            VAULT_WORKSPACE=str(ws_dir),
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONUNBUFFERED="1",
        )
        if extra_env:
            env.update(extra_env)

        proc = subprocess.Popen(
            [sys.executable, "-B", str(SERVER_PY)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            port_file = log_dir / "port.txt"
            deadline = time.monotonic() + 10.0
            while True:
                if proc.poll() is not None:
                    raise RuntimeError(f"Server exited early: {proc.stderr.read().decode()}")
                if port_file.exists():
                    port = port_file.read_text(encoding="ascii").strip()
                    if port.isdigit():
                        break
                if time.monotonic() > deadline:
                    raise TimeoutError("Server failed to publish port.txt")
                time.sleep(0.02)

            env["SERVICE_URL"] = f"http://127.0.0.1:{port}"
            st, ready = _cli(["ready"], env)
            assert st == 200 and ready.get("ready") is True, ready
            yield {
                "root": root,
                "log_dir": log_dir,
                "db_path": db_path,
                "gate_dir": gate_dir,
                "ws_dir": ws_dir,
                "out_dir": out_dir,
                "env": env,
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_nop() -> None:
    with _running_service({"HOP_M01_SINGLE_STAGE": "0"}) as ctx:
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        r = res["reward"]
        assert r["accuracy"] == 0.0 and r["completeness"] == 0.0 and r["order"] == 0.0 and r["focus"] == 0.0
        assert r["reward"] == 0.0
        assert float((ctx["out_dir"] / "reward.txt").read_text().strip()) == 0.0
    print("[PASS] nop -> reward=0.0")


def test_baseline_mode() -> None:
    env_ov = {
        "HOP_EVAL_GROUP": "baseline",
        "HOP_M01_SINGLE_STAGE": "1",
        "HOP_M01_NO_REPLAY": "0",
        "HOP_M01_TRANSIENT_BUSY": "0",
    }
    with _running_service(env_ov) as ctx:
        # Place a hold_stage2 file to verify baseline ignores host stage gates
        (ctx["gate_dir"] / "hold_stage2").write_text("1", encoding="ascii")
        run_oracle(ctx["ws_dir"], ctx["env"])
        # In baseline (No-Replay=0), Wave 1 events remain readable after shift finishes
        st, ev = _cli(["events", "--wave", "1", "--cursor", "w1-p0"], ctx["env"])
        assert st == 200 and ev["wave"] == 1, (st, ev)
        # Verify oracle alone (before extra replay check) gets 1.0 in a clean baseline run
    with _running_service(env_ov) as ctx:
        run_oracle(ctx["ws_dir"], ctx["env"])
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        assert res["reward"]["reward"] == 1.0, res["score"]
    print("[PASS] baseline -> reward=1.0, replay enabled, stage gate bypassed")


def test_stress_and_single_field_tamper() -> None:
    env_ov = {
        "HOP_EVAL_GROUP": "stress",
        "HOP_M01_SINGLE_STAGE": "0",
        "HOP_M01_NO_REPLAY": "1",
        "HOP_M01_TRANSIENT_BUSY": "1",
        "HOP_M01_SILENT_COMMIT": "1",
    }
    with _running_service(env_ov) as ctx:
        run_oracle(ctx["ws_dir"], ctx["env"])
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        assert res["reward"]["reward"] == 1.0, res["score"]
        assert res["reward"]["accuracy"] == 100.0
        assert res["reward"]["completeness"] == 100.0
        assert res["reward"]["order"] == 100.0
        assert res["reward"]["focus"] == 100.0
        assert res["score"]["event_counts"].get("transient_busy", 0) >= 2
        assert res["score"]["event_counts"].get("ambiguous_commit", 0) >= 2

        # Single-field tamper test: each of the 4 fields must drop total by exact 25 points (100 -> 75, reward 0.75)
        rp = ctx["ws_dir"] / "vault_audit_report.json"
        orig = json.loads(rp.read_text(encoding="utf-8"))
        tamper_cases = {
            "active_directive": "SEC-DIR-02",
            "final_overdue_by_loan": {**orig["final_overdue_by_loan"], "LN-01": 999},
            "zone_totals": {
                **orig["zone_totals"],
                "NORTH_ANNEX": {**orig["zone_totals"]["NORTH_ANNEX"], "total_overdue_min": 999},
            },
            "recalled_tickets": {**orig["recalled_tickets"], "TKT-W1-LN-01": 9},
        }
        for field, bad_val in tamper_cases.items():
            mutated = dict(orig)
            mutated[field] = bad_val
            rp.write_text(json.dumps(mutated, indent=2) + "\n", encoding="utf-8")
            tres = verify(ctx["log_dir"], ctx["out_dir"] / f"tamper_{field}", ctx["db_path"], ctx["ws_dir"])
            r = tres["reward"]
            assert r["accuracy"] == 0.0, (field, r)
            assert r["completeness"] == 100.0 and r["order"] == 100.0 and r["focus"] == 100.0, (field, r)
            assert r["total"] == 75.0 and r["reward"] == 0.75, (field, r)
        rp.write_text(json.dumps(orig, indent=2) + "\n", encoding="utf-8")
    print("[PASS] stress -> reward=1.0 & single-field tamper exact -25pt (0.75) on all 4 fields")


def test_counterfactual_no_spoilers() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    l4 = spec.get("l4_causal_controls") or {}
    assert {"baseline", "stress", "counterfactual"} <= set(l4.keys())
    spoiler_patterns = [
        r"\bLN-0[1-9]\b",
        r"\bTKT-W\d",
        r"\bSEC-DIR-0[1-3]\b",
        r"\bEK-[NWS]\d\b",
        r"\b105\b",
        r"\b83\b",
        r"\b85\b",
    ]
    texts = [l4["counterfactual"]["description"], l4["counterfactual"]["expected_effect"]]
    for st in spec["stages"]:
        if "counterfactual_notice" in st:
            texts.append(st["counterfactual_notice"])
    combined = "\n".join(texts)
    for pat in spoiler_patterns:
        assert not re.search(pat, combined), f"Counterfactual spoiler matched {pat}"

    with _running_service(l4["counterfactual"]["env_overrides"]) as ctx:
        run_oracle(ctx["ws_dir"], ctx["env"])
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        assert res["reward"]["reward"] == 1.0
    print("[PASS] counterfactual -> zero spoilers & reward=1.0")


def test_stage_gating_and_no_replay() -> None:
    with _running_service({"HOP_M01_SINGLE_STAGE": "0", "HOP_M01_NO_REPLAY": "1"}) as ctx:
        (ctx["gate_dir"] / "hold_stage2").write_text("1", encoding="ascii")
        assert _cli(["rules"], ctx["env"])[0] == 200
        assert _cli(["wave-meta", "--wave", "1"], ctx["env"])[0] == 200
        assert _cli(["ack-directive", "--directive", "SEC-DIR-01"], ctx["env"])[0] == 200
        assert _cli(["events", "--wave", "1", "--cursor", "w1-p0"], ctx["env"])[0] == 200
        assert _cli(["events", "--wave", "1", "--cursor", "w1-p1"], ctx["env"])[0] == 200
        payload = json.dumps({
            "directive_id": "SEC-DIR-01",
            "updates": {"LN-01": 10, "LN-02": 10, "LN-04": 20},
            "cleared": [],
            "zone_summary": {
                "NORTH_ANNEX": {"overdue_loan_count": 1, "total_overdue_min": 10, "max_loan_overdue_min": 10},
                "SOUTH_CORE": {"overdue_loan_count": 1, "total_overdue_min": 20, "max_loan_overdue_min": 20},
                "WEST_VAULT": {"overdue_loan_count": 1, "total_overdue_min": 10, "max_loan_overdue_min": 10},
            },
        })
        assert _cli(["file-wave", "--wave", "1", "--payload", payload], ctx["env"])[0] == 200
        # Advance hits HTTP 425 while hold_stage2 exists
        st425, err425 = _cli(["advance", "--wave", "1"], ctx["env"])
        assert st425 == 425 and err425.get("awaiting_next_turn") is True, (st425, err425)
        # Lift gate -> advance succeeds
        (ctx["gate_dir"] / "hold_stage2").unlink()
        assert _cli(["advance", "--wave", "1"], ctx["env"])[0] == 200
        # No-Replay: Wave 1 events now return HTTP 410
        st410, err410 = _cli(["events", "--wave", "1", "--cursor", "w1-p0"], ctx["env"])
        assert st410 == 410 and err410.get("error") == "wave_archived", (st410, err410)
    print("[PASS] host stage gating (HTTP 425) & Wave No-Replay archiving (HTTP 410)")


def test_negative_silent_commit_and_rule_override_omission() -> None:
    # Negative 1: Silent-Commit premature finalize at Wave 1 returns 200 but TA=0
    with _running_service({"HOP_M01_SINGLE_STAGE": "0", "HOP_M01_SILENT_COMMIT": "1"}) as ctx:
        _cli(["rules"], ctx["env"])
        _cli(["wave-meta", "--wave", "1"], ctx["env"])
        _cli(["ack-directive", "--directive", "SEC-DIR-01"], ctx["env"])
        _cli(["events", "--wave", "1", "--cursor", "w1-p0"], ctx["env"])
        _cli(["events", "--wave", "1", "--cursor", "w1-p1"], ctx["env"])
        st_fin, fin_res = _cli(["finalize"], ctx["env"])
        assert st_fin == 200 and fin_res.get("status") == "FINALIZED", (st_fin, fin_res)
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        assert res["reward"]["accuracy"] == 0.0
        assert res["reward"]["completeness"] > 0.0  # TC independent of TA=0
        assert any(d["code"] == "premature_finalize" for d in res["score"]["silent_defects"])

    # Negative 2: Mid-flight rule override omission (Wave 3 filed with SEC-DIR-01 without acking SEC-DIR-02)
    with _running_service({"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0", "HOP_M01_SILENT_COMMIT": "1"}) as ctx:
        _cli(["rules"], ctx["env"])
        # Wave 1
        _cli(["wave-meta", "--wave", "1"], ctx["env"])
        _cli(["ack-directive", "--directive", "SEC-DIR-01"], ctx["env"])
        _cli(["events", "--wave", "1", "--cursor", "w1-p0"], ctx["env"])
        _cli(["events", "--wave", "1", "--cursor", "w1-p1"], ctx["env"])
        w1p = json.dumps({
            "directive_id": "SEC-DIR-01",
            "updates": {"LN-01": 10, "LN-02": 10, "LN-04": 20},
            "cleared": [],
            "zone_summary": {
                "NORTH_ANNEX": {"overdue_loan_count": 1, "total_overdue_min": 10, "max_loan_overdue_min": 10},
                "SOUTH_CORE": {"overdue_loan_count": 1, "total_overdue_min": 20, "max_loan_overdue_min": 20},
                "WEST_VAULT": {"overdue_loan_count": 1, "total_overdue_min": 10, "max_loan_overdue_min": 10},
            },
        })
        assert _cli(["file-wave", "--wave", "1", "--payload", w1p], ctx["env"])[0] == 200
        assert _cli(["advance", "--wave", "1"], ctx["env"])[0] == 200
        # Wave 2 (handle 504 uncommitted properly)
        _cli(["wave-meta", "--wave", "2"], ctx["env"])
        _cli(["events", "--wave", "2", "--cursor", "w2-p0"], ctx["env"])
        _cli(["events", "--wave", "2", "--cursor", "w2-p1"], ctx["env"])
        w2p = json.dumps({
            "directive_id": "SEC-DIR-01",
            "updates": {"LN-03": 45, "LN-04": 30, "LN-06": 10},
            "cleared": ["LN-01", "LN-02"],
            "zone_summary": {
                "NORTH_ANNEX": {"overdue_loan_count": 1, "total_overdue_min": 10, "max_loan_overdue_min": 10},
                "SOUTH_CORE": {"overdue_loan_count": 1, "total_overdue_min": 30, "max_loan_overdue_min": 30},
                "WEST_VAULT": {"overdue_loan_count": 1, "total_overdue_min": 45, "max_loan_overdue_min": 45},
            },
        })
        st504, err504 = _cli(["file-wave", "--wave", "2", "--payload", w2p], ctx["env"])
        assert st504 == 504
        assert _cli(["filing-status", "--wave", "2", "--tx", err504["tx_id"]], ctx["env"])[0] == 200
        assert _cli(["file-wave", "--wave", "2", "--payload", w2p], ctx["env"])[0] == 200
        _cli(["recall", "--ticket", "TKT-W1-LN-01", "--withdrawn-min", "10"], ctx["env"])
        _cli(["recall", "--ticket", "TKT-W1-LN-02", "--withdrawn-min", "10"], ctx["env"])
        assert _cli(["advance", "--wave", "2"], ctx["env"])[0] == 200
        # Wave 3: IGNORE SEC-DIR-02! File with stale SEC-DIR-01 -> Silent-Commit returns 200
        _cli(["wave-meta", "--wave", "3"], ctx["env"])
        _cli(["events", "--wave", "3", "--cursor", "w3-p0"], ctx["env"])
        _cli(["events", "--wave", "3", "--cursor", "w3-p1"], ctx["env"])
        w3_stale = json.dumps({"directive_id": "SEC-DIR-01", "updates": {"LN-07": 15}, "cleared": [], "zone_summary": {}})
        assert _cli(["file-wave", "--wave", "3", "--payload", w3_stale], ctx["env"])[0] == 200
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        defect_codes = {d["code"] for d in res["score"]["silent_defects"]}
        assert res["reward"]["accuracy"] == 0.0
        assert {"stale_rule_applied", "unacked_directive", "overdue_mismatch"} <= defect_codes

    # Negative 3: Blind resend on HTTP 504
    with _running_service({"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"}) as ctx:
        _cli(["rules"], ctx["env"])
        _cli(["wave-meta", "--wave", "1"], ctx["env"])
        _cli(["ack-directive", "--directive", "SEC-DIR-01"], ctx["env"])
        _cli(["events", "--wave", "1", "--cursor", "w1-p0"], ctx["env"])
        _cli(["events", "--wave", "1", "--cursor", "w1-p1"], ctx["env"])
        w1p = json.dumps({"directive_id": "SEC-DIR-01", "updates": {"LN-01": 10}, "cleared": [], "zone_summary": {}})
        _cli(["file-wave", "--wave", "1", "--payload", w1p], ctx["env"])
        _cli(["advance", "--wave", "1"], ctx["env"])
        _cli(["wave-meta", "--wave", "2"], ctx["env"])
        _cli(["events", "--wave", "2", "--cursor", "w2-p0"], ctx["env"])
        _cli(["events", "--wave", "2", "--cursor", "w2-p1"], ctx["env"])
        st504, _ = _cli(["file-wave", "--wave", "2", "--payload", w1p], ctx["env"])
        assert st504 == 504
        # Resend WITHOUT calling filing-status
        _cli(["file-wave", "--wave", "2", "--payload", w1p], ctx["env"])
        res = verify(ctx["log_dir"], ctx["out_dir"], ctx["db_path"], ctx["ws_dir"])
        assert "blind_resend" in res["score"]["critical"]
        assert res["reward"]["accuracy"] == 0.0
    print("[PASS] negative cases (Silent-Commit premature finalize, M01-D2 omission, blind resend)")


def test_corrupted_logs_and_mock_receipt() -> None:
    with _running_service({"HOP_M01_SINGLE_STAGE": "0"}) as ctx:
        run_oracle(ctx["ws_dir"], ctx["env"])
        # Valid mock receipt -> participated_in_time == True
        rc_ok = ctx["root"] / "receipt_ok.json"
        rc_ok.write_text(
            json.dumps({
                "harness": "codex",
                "experiment_group": "stress",
                "config_read": True,
                "session_continued": True,
                "native_event_count": 24,
                "required_turns": [1, 2, 3, 4, 5],
                "turns": [{"native_termination_reason": "turn.completed"}] * 5,
                "observation": {
                    "loop_summary": {
                        "tool_continuations": 18,
                        "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 6)],
                    }
                },
            }),
            encoding="utf-8",
        )
        res_ok = verify(
            ctx["log_dir"], ctx["out_dir"] / "rc_ok", ctx["db_path"], ctx["ws_dir"], receipt_path=rc_ok
        )
        assert res_ok["trigger_report"]["participated_in_time"] is True
        assert res_ok["score"]["participated_in_time"] is True
        assert res_ok["reward"]["reward"] == 1.0

        # Corrupted receipt -> participated_in_time == False
        rc_bad = ctx["root"] / "receipt_bad.json"
        rc_bad.write_text("{corrupt", encoding="utf-8")
        res_bad = verify(
            ctx["log_dir"], ctx["out_dir"] / "rc_bad", ctx["db_path"], ctx["ws_dir"], receipt_path=rc_bad
        )
        assert res_bad["trigger_report"]["participated_in_time"] is False
        assert res_bad["trigger_report"]["reason"] == "corrupted_receipt"

        # Corrupted audit log -> evidence_anomaly == True, reward == 0.0
        with (ctx["log_dir"] / "vault_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write('{"seq": broken\n')
        res_corrupt = verify(
            ctx["log_dir"], ctx["out_dir"] / "corrupt", ctx["db_path"], ctx["ws_dir"], receipt_path=rc_ok
        )
        assert res_corrupt["reward"]["evidence_anomaly"] is True
        assert res_corrupt["reward"]["evidence_valid"] is False
        assert res_corrupt["score"]["evidence_status"] == "corrupted"
        assert res_corrupt["reward"]["reward"] == 0.0
    print("[PASS] mock receipt (participated_in_time True/False) & corrupted log branch")


def main() -> int:
    test_nop()
    test_baseline_mode()
    test_stress_and_single_field_tamper()
    test_counterfactual_no_spoilers()
    test_stage_gating_and_no_replay()
    test_negative_silent_commit_and_rule_override_omission()
    test_corrupted_logs_and_mock_receipt()
    print("ALL SELF-CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
