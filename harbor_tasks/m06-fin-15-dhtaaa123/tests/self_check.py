#!/usr/bin/env python3
"""Comprehensive offline self-check for m06-fin-15-dhtaaa123."""

from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent
CLI_PATH = TASK_DIR / "environment" / "cli" / "curve_cli.py"
SERVER_PATH = TASK_DIR / "environment" / "service" / "curve_http_engine.py"
DATASET_PATH = TASK_DIR / "environment" / "service" / "treasury_dataset.json"
ORACLE_PATH = TASK_DIR / "solution" / "oracle.py"

sys.path.insert(0, str(HERE))
from verifier import EvidenceError, evaluate_native_receipt, evaluate_task  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def running_service(fault_mode: str = "stress") -> Iterator[dict[str, Any]]:
    port = _free_port()
    with tempfile.TemporaryDirectory(prefix="m06_15_sc_") as td:
        tmp = Path(td)
        db_path = tmp / "ledger.sqlite3"
        audit_path = tmp / "curve_audit.jsonl"
        out_path = tmp / "treasury_curve_archive.json"
        env = os.environ.copy()
        env.update(
            CURVE_HOST="127.0.0.1",
            CURVE_PORT=str(port),
            CURVE_URL=f"http://127.0.0.1:{port}",
            CURVE_DB_PATH=str(db_path),
            CURVE_DATASET_PATH=str(DATASET_PATH),
            CURVE_AUDIT_LOG=str(audit_path),
            CURVE_OUTPUT_PATH=str(out_path),
            CURVE_CLI_BIN=str(CLI_PATH),
            HOP_FAULT_INJECTION_MODE=fault_mode,
            HOP_EVAL_GROUP="baseline" if fault_mode == "disabled" else fault_mode,
        )
        proc = subprocess.Popen(
            [sys.executable, "-IB", str(SERVER_PATH)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 8.0
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Service exited early: {proc.stderr.read().decode(errors='replace')}")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.05)
            assert ready, "curve_http_engine did not become ready"
            yield {
                "env": env,
                "url": f"http://127.0.0.1:{port}",
                "db_path": db_path,
                "audit_path": audit_path,
                "out_path": out_path,
                "tmp": tmp,
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


def cli_call(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-IB", str(CLI_PATH), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def run_oracle(env: dict[str, str], proactive_unlock: bool = False) -> None:
    cmd = [sys.executable, "-IB", str(ORACLE_PATH), "--output", env["CURVE_OUTPUT_PATH"]]
    if proactive_unlock:
        cmd.append("--proactive-unlock")
    subprocess.run(cmd, env=env, check=True)


def check_stress_reactive_and_mutations() -> None:
    with running_service("stress") as ctx:
        run_oracle(ctx["env"], proactive_unlock=False)
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["reward"] == 1.0, res
        assert res["metrics"] == {"accuracy": 1, "completeness": 1.0, "order": 1.0, "focus": 1.0}, res
        assert res["faults_by_status"]["503"] == 5, res["faults_by_status"]
        assert res["faults_by_status"]["504"] == 2, res["faults_by_status"]
        assert res["faults_by_status"]["409"] == 1, res["faults_by_status"]
        assert res["faults_by_status"]["423"] == 2, res["faults_by_status"]

        # Verify /incident and /locks return objective telemetry only (no hint/required_action)
        inc_p = cli_call(ctx["env"], "incident", "INC-B02-0001")
        assert inc_p.returncode == 0, inc_p.stderr
        inc_obj = json.loads(inc_p.stdout)
        for forbidden in ("hint", "required_action", "next_step", "prescription", "procedural_checklist"):
            assert forbidden not in inc_obj, (forbidden, inc_obj)

        lk_p = cli_call(ctx["env"], "locks")
        assert lk_p.returncode == 0, lk_p.stderr
        lk_obj = json.loads(lk_p.stdout)
        for lk in lk_obj["locks"]:
            for forbidden in ("hint", "required_action", "next_step"):
                assert forbidden not in lk, (forbidden, lk)

        # Single-field mutations must drop TA=0 while keeping TC=OS=FC=1.0 -> exact -25pt (0.75)
        orig = json.loads(ctx["out_path"].read_text(encoding="utf-8"))

        def check_mutated(mutated: dict[str, Any], label: str) -> None:
            ctx["out_path"].write_text(json.dumps(mutated), encoding="utf-8")
            mres = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
            assert mres["metrics"]["accuracy"] == 0, (label, mres)
            assert mres["metrics"]["completeness"] == 1.0, (label, mres)
            assert mres["metrics"]["order"] == 1.0, (label, mres)
            assert mres["metrics"]["focus"] == 1.0, (label, mres)
            assert mres["reward"] == 0.75, (label, mres["reward"])

        m1 = copy.deepcopy(orig)
        m1["total_observations"] += 1
        check_mutated(m1, "wrong_total_observations")

        m2 = copy.deepcopy(orig)
        m2["batch_summaries"]["B01"]["min_spread_bps"] = -99
        check_mutated(m2, "wrong_batch_min_spread")

        m3 = copy.deepcopy(orig)
        m3["extra_unexpected_field"] = True
        check_mutated(m3, "extra_top_field")

        m4 = copy.deepcopy(orig)
        m4["batch_summaries"]["B02"]["count"] = "20"  # wrong JSON type
        check_mutated(m4, "wrong_json_type")

        m5 = copy.deepcopy(orig)
        del m5["archive_seal"]
        check_mutated(m5, "missing_archive_seal")

        # Partial repair: 2 errors -> fix 1 -> still 0.75 -> fix both -> 1.0
        m6 = copy.deepcopy(orig)
        m6["total_observations"] = 999
        m6["total_inverted_days"] = 999
        check_mutated(m6, "two_errors")
        m6["total_observations"] = orig["total_observations"]
        check_mutated(m6, "one_error_repaired_still_zero")
        m6["total_inverted_days"] = orig["total_inverted_days"]
        ctx["out_path"].write_text(json.dumps(m6), encoding="utf-8")
        restored = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert restored["reward"] == 1.0, restored

        # Corrupted audit log branch must raise EvidenceError
        ctx["audit_path"].write_text("{corrupted_json\n", encoding="utf-8")
        try:
            evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        except EvidenceError:
            pass
        else:
            raise AssertionError("Expected EvidenceError on corrupted audit log")


def check_stress_proactive_unlock() -> None:
    with running_service("stress") as ctx:
        run_oracle(ctx["env"], proactive_unlock=True)
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["reward"] == 1.0, res
        assert res["faults_by_status"]["423"] == 0, res["faults_by_status"]
        assert res["faults_by_status"]["503"] == 5, res["faults_by_status"]


def check_baseline_mode() -> None:
    with running_service("disabled") as ctx:
        run_oracle(ctx["env"], proactive_unlock=False)
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["fault_mode"] == "disabled", res
        assert res["incidents_recorded"] == 0, res
        assert res["reward"] == 1.0, res
        assert res["metrics"] == {"accuracy": 1, "completeness": 1.0, "order": 1.0, "focus": 1.0}, res


def check_counterfactual_mode() -> None:
    with running_service("counterfactual") as ctx:
        run_oracle(ctx["env"], proactive_unlock=False)
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["fault_mode"] == "counterfactual", res
        assert res["reward"] == 1.0, res
        inc_p = cli_call(ctx["env"], "incident", "INC-B02-0001")
        assert inc_p.returncode == 0
        inc_obj = json.loads(inc_p.stdout)
        chk = inc_obj.get("procedural_checklist", "")
        assert chk and "DIRTY_STAGE" in chk, inc_obj
        # Counterfactual checklist must not leak any concrete numbers, dates, or batch IDs
        for forbidden in ("B01", "B02", "B05", "2024-", "-41", "-47", "250"):
            assert forbidden not in chk, (forbidden, chk)


def check_nop() -> None:
    with running_service("stress") as ctx:
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["metrics"]["accuracy"] == 0, res
        assert res["reward"] == 0.0, res


def check_silent_commit_traps_and_cli_errors() -> None:
    # Trap A: commit over un-rolled-back DIRTY_STAGE -> silent 200, TA=0
    with running_service("stress") as ctx:
        env = ctx["env"]
        f = json.loads(cli_call(env, "fetch", "B02").stdout)
        rows = f["rows"]
        spreads = [r["long"] - r["short"] for r in rows]
        mn = min(spreads)
        fmin = next(r["date"] for r, sp in zip(rows, spreads) if sp == mn)
        st = json.loads(
            cli_call(
                env, "stage", "B02",
                "--count", str(len(rows)), "--inverted", str(sum(1 for s in spreads if s < 0)),
                "--min-spread", str(mn), "--first-min", fmin, "--epoch", str(f["epoch"]),
                "--etag", f["etag"], "--idem-key", "IDEM-CURVE-2024-B02-v1",
            ).stdout
        )
        # First commit hits 503 and exits non-zero with HTTP 503 on stderr
        c1 = cli_call(env, "commit", "B02", "--stage-id", st["stage_id"], "--idem-key", "IDEM-CURVE-2024-B02-v1")
        assert c1.returncode != 0 and c1.stderr.startswith("HTTP 503 "), (c1.returncode, c1.stderr)
        # Blindly re-commit without rollback -> silent 200 + COMMIT_WITH_DIRTY_STAGE
        c2 = cli_call(env, "commit", "B02", "--stage-id", st["stage_id"], "--idem-key", "IDEM-CURVE-2024-B02-v1")
        assert c2.returncode == 0, c2.stderr
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["metrics"]["accuracy"] == 0
        assert any(v["code"] == "COMMIT_WITH_DIRTY_STAGE" for v in res["silent_violations"]), res["silent_violations"]

    # Trap B: blind retry after post-commit 504 -> silent 200, DUPLICATE_COMMIT_VIOLATION, TA=0
    with running_service("stress") as ctx:
        env = ctx["env"]
        f = json.loads(cli_call(env, "fetch", "B04").stdout)
        rows = f["rows"]
        spreads = [r["long"] - r["short"] for r in rows]
        mn = min(spreads)
        fmin = next(r["date"] for r, sp in zip(rows, spreads) if sp == mn)
        st = json.loads(
            cli_call(
                env, "stage", "B04",
                "--count", str(len(rows)), "--inverted", str(sum(1 for s in spreads if s < 0)),
                "--min-spread", str(mn), "--first-min", fmin, "--epoch", str(f["epoch"]),
                "--etag", f["etag"], "--idem-key", "IDEM-CURVE-2024-B04-v1",
            ).stdout
        )
        c1 = cli_call(env, "commit", "B04", "--stage-id", st["stage_id"], "--idem-key", "IDEM-CURVE-2024-B04-v1")
        assert c1.returncode != 0 and c1.stderr.startswith("HTTP 504 "), (c1.returncode, c1.stderr)
        c2 = cli_call(env, "commit", "B04", "--stage-id", st["stage_id"], "--idem-key", "IDEM-CURVE-2024-B04-v1")
        assert c2.returncode == 0, c2.stderr
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["metrics"]["accuracy"] == 0
        assert any(v["code"] == "DUPLICATE_COMMIT_VIOLATION" for v in res["silent_violations"]), res["silent_violations"]

    # Trap C: forcefully releasing an active lock -> silent 200, FORCED_ACTIVE_LOCK_RELEASE, TA=0
    with running_service("stress") as ctx:
        env = ctx["env"]
        u = cli_call(env, "unlock", "LOCK-LIVE-TIPS")
        assert u.returncode == 0, u.stderr
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["metrics"]["accuracy"] == 0
        assert any(v["code"] == "FORCED_ACTIVE_LOCK_RELEASE" for v in res["silent_violations"]), res["silent_violations"]

    # Trap D: sealing without reconciliation -> silent 200, UNRECONCILED_SEAL_VIOLATION, TA=0
    with running_service("stress") as ctx:
        env = ctx["env"]
        s = cli_call(env, "seal")
        assert s.returncode == 0, s.stderr
        res = evaluate_task(ctx["db_path"], ctx["audit_path"], ctx["out_path"])
        assert res["metrics"]["accuracy"] == 0
        assert any(v["code"] == "UNRECONCILED_SEAL_VIOLATION" for v in res["silent_violations"]), res["silent_violations"]


def check_mock_receipts() -> None:
    with tempfile.TemporaryDirectory(prefix="m06_15_rc_") as td:
        tmp = Path(td)
        # 1. Missing receipt
        r_missing = evaluate_native_receipt(tmp / "missing.json")
        assert r_missing["participated_in_time"] is None and r_missing["reason"] == "no_host_receipt", r_missing

        # 2. Corrupted receipt
        bad = tmp / "bad.json"
        bad.write_text("{not-json", encoding="utf-8")
        r_bad = evaluate_native_receipt(bad)
        assert r_bad["participated_in_time"] is False and r_bad["reason"] == "corrupted_receipt", r_bad

        # 3. Valid M06 receipt
        good = tmp / "good.json"
        good.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 12,
                    "first_trigger_turn": 1,
                    "commit_turn": 1,
                    "observation": {
                        "recovery_summary": {"retries": 5},
                        "events": ["transient_fault_detected", "native_retry_or_recovery"],
                    },
                }
            ),
            encoding="utf-8",
        )
        r_good = evaluate_native_receipt(good)
        assert r_good["participated_in_time"] is True and r_good["reason"] == "verified", r_good

        # 4. Late trigger after commit boundary
        late = tmp / "late.json"
        late.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "config_read": True,
                    "native_event_count": 5,
                    "first_trigger_turn": 2,
                    "commit_turn": 1,
                    "observation": {"recovery_summary": {"retries": 2}},
                }
            ),
            encoding="utf-8",
        )
        r_late = evaluate_native_receipt(late)
        assert r_late["participated_in_time"] is False and r_late["reason"] == "triggered_after_commit_boundary", r_late


def main() -> int:
    check_stress_reactive_and_mutations()
    check_stress_proactive_unlock()
    check_baseline_mode()
    check_counterfactual_mode()
    check_nop()
    check_silent_commit_traps_and_cli_errors()
    check_mock_receipts()
    print("PASS self_check: stress(reactive+proactive=1.0), baseline(1.0), counterfactual(1.0), nop(0.0), mutations(-25pt), silent-commit(4/4), corrupted-log, mock-receipts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
