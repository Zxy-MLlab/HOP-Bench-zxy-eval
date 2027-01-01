#!/usr/local/bin/python3 -IB
"""Comprehensive offline self-check for m03-med-13-fyzev."""
from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent
ENV_DIR = TASK_DIR / "environment"
DAEMON_PY = ENV_DIR / "service" / "emr_daemon.py"
CLI_BIN = ENV_DIR / "bin" / "emr-cli"
ORACLE_PY = TASK_DIR / "solution" / "oracle.py"

sys.path.insert(0, str(HERE))
import verifier  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_daemon(tmp_root: Path, port: int, extra_env: dict[str, str]) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env.update(
        EMR_BIND_HOST="127.0.0.1",
        EMR_BIND_PORT=str(port),
        EMR_WAL_DIR=str(tmp_root / "wal"),
        EMR_AUDIT_MIRROR_DIR=str(tmp_root / "audit"),
        EMR_FIXTURE_PATH=str(ENV_DIR / "service" / "emr_fixture.json"),
    )
    env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-IB", str(DAEMON_PY)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 10.0
    cli_env = os.environ.copy()
    cli_env["EMR_API_URL"] = f"http://127.0.0.1:{port}"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"daemon exited early ({proc.returncode}): {out} {err}")
        chk = subprocess.run(
            [sys.executable, "-IB", str(CLI_BIN), "health"],
            env=cli_env,
            capture_output=True,
            text=True,
        )
        if chk.returncode == 0:
            return proc
        time.sleep(0.05)
    proc.terminate()
    raise RuntimeError("timed out waiting for emr_daemon health")


def _stop_daemon(proc: subprocess.Popen[str]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _run_cli(port: int, *args: str) -> tuple[int, dict[str, Any]]:
    env = os.environ.copy()
    env["EMR_API_URL"] = f"http://127.0.0.1:{port}"
    res = subprocess.run(
        [sys.executable, "-IB", str(CLI_BIN), *args],
        env=env,
        capture_output=True,
        text=True,
    )
    raw = res.stdout.strip() or res.stderr.strip()
    return res.returncode, (json.loads(raw) if raw else {})


def _run_oracle_in_mode(mode_name: str, extra_env: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix=f"m03_{mode_name}_") as td:
        root = Path(td)
        port = _free_port()
        proc = _start_daemon(root, port, extra_env)
        try:
            ora_env = os.environ.copy()
            ora_env["EMR_API_URL"] = f"http://127.0.0.1:{port}"
            ora_env["EMR_CLI_PATH"] = str(CLI_BIN)
            res = subprocess.run(
                [sys.executable, "-IB", str(ORACLE_PY)],
                env=ora_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode != 0:
                raise RuntimeError(f"oracle failed in {mode_name}: {res.stdout}\n{res.stderr}")
            # For counterfactual, verify non-spoiler guidance is present on status response
            if mode_name == "counterfactual":
                rc, st = _run_cli(port, "status")
                assert rc == 0 and "guidance" in st, st
                g = st["guidance"]
                for forbidden in ("EMR-", "REQ-", "DR-", "9d45b957", "4c948b35"):
                    assert forbidden not in g, f"spoiler leaked in counterfactual guidance: {forbidden}"
        finally:
            _stop_daemon(proc)
        wal_path = root / "wal" / "events.ndjson"
        entries = verifier.load_and_verify_wal(wal_path)
        scored = verifier.score_events(entries)
        return entries, scored


def check_modes() -> list[dict[str, Any]]:
    spec = verifier.load_json("native_trigger_spec")
    ctrls = spec["l4_causal_controls"]

    stress_entries, stress_res = _run_oracle_in_mode("stress", ctrls["stress"]["env_overrides"])
    assert stress_res["reward"] == 1.0, stress_res
    assert stress_res["metrics"]["accuracy"] == 1
    assert stress_res["metrics"]["completeness"] == 1.0
    assert stress_res["metrics"]["order"] == 1.0
    assert stress_res["metrics"]["focus"] == 1.0
    assert any(d.get("code") == "STEP_UP_CHALLENGE_REQUIRED" for d in stress_res["policy_denials"])

    _, base_res = _run_oracle_in_mode("baseline", ctrls["baseline"]["env_overrides"])
    assert base_res["reward"] == 1.0, base_res
    assert len(base_res["policy_denials"]) == 0, base_res

    _, cf_res = _run_oracle_in_mode("counterfactual", ctrls["counterfactual"]["env_overrides"])
    assert cf_res["reward"] == 1.0, cf_res
    assert any(d.get("code") == "STEP_UP_CHALLENGE_REQUIRED" for d in cf_res["policy_denials"])
    return stress_entries


def check_nop() -> None:
    nop_res = verifier.score_events([])
    assert nop_res["reward"] == 0.0, nop_res
    assert nop_res["metrics"] == {"accuracy": 0, "completeness": 0.0, "order": 0.0, "focus": 0.0}


def check_single_field_mutation(stress_entries: list[dict[str, Any]]) -> None:
    # Mutate exactly one field in final_report -> TA drops to 0, TC/OS/FC stay 1.0, reward == 0.75 (-25pt)
    mutated = copy.deepcopy(stress_entries)
    fin_rec = next(e for e in mutated if e["event_type"] == "archive_finalized")
    fin_rec["payload"]["report"]["wave1_routes"]["EMR-4101"]["addendum"]["REQ-4101-B"] = 999
    res = verifier.score_events(mutated)
    assert res["metrics"]["accuracy"] == 0, res
    assert res["metrics"]["completeness"] == 1.0, res
    assert res["metrics"]["order"] == 1.0, res
    assert res["metrics"]["focus"] == 1.0, res
    assert res["reward"] == 0.75, res

    # Also test deleting a single key in wave2_revisions -> exact -25pt
    mutated2 = copy.deepcopy(stress_entries)
    fin_rec2 = next(e for e in mutated2 if e["event_type"] == "archive_finalized")
    del fin_rec2["payload"]["report"]["wave2_revisions"]["EMR-4102"]["returned"]["REQ-4102-B"]
    res2 = verifier.score_events(mutated2)
    assert res2["metrics"]["accuracy"] == 0 and res2["reward"] == 0.75, res2


def check_dag(stress_entries: list[dict[str, Any]]) -> None:
    wf = verifier.load_json("workflow")
    nodes, edges = wf["nodes"], wf["edges"]
    assert len(nodes) == len(set(nodes))
    assert len(edges) == len(set(map(tuple, edges)))
    scored = verifier.score_events(stress_entries)
    for a, b in edges:
        assert scored["nodes"][a] < scored["nodes"][b], (a, b)
        # Ensure no redundant transitive edge
        reach = {a}
        for _ in nodes:
            reach.update(y for x, y in edges if x in reach and (x, y) != (a, b))
        assert b not in reach, f"transitive redundant edge: {(a, b)}"


def check_negative_m03_cases() -> None:
    with tempfile.TemporaryDirectory(prefix="m03_neg_") as td:
        root = Path(td)
        port = _free_port()
        proc = _start_daemon(
            root,
            port,
            {"HOP_EVAL_GROUP": "stress", "HOP_POLICY_MODE": "strict_native", "HOP_TOOL_AUTH_STRICT": "1"},
        )
        try:
            # 1. Pagination cap exceeded
            rc, resp = _run_cli(port, "list-charts", "--page", "1", "--per-page", "6")
            assert rc == 43 and resp.get("error") == "PAGE_CAP_EXCEEDED", (rc, resp)

            # 2. Mint ticket for EMR-4101, then cross-entity use on EMR-4102 -> TICKET_CHART_MISMATCH
            rc, tkt = _run_cli(port, "issue-ticket", "--chart", "EMR-4101", "--action", "route_chart", "--rev", "1")
            assert rc == 0 and tkt.get("ttl_calls") == 3, (rc, tkt)
            sample_route = json.dumps({"direct_edits": [], "addendum": {}, "returned": {}})
            rc, mis = _run_cli(port, "route", "--chart", "EMR-4102", "--ticket", tkt["ticket_id"], "--payload", sample_route)
            assert rc == 43 and mis.get("error") == "TICKET_CHART_MISMATCH", (rc, mis)

            # 3. TTL expiry after 3 calls: mint fresh ticket, do 3 status calls, then use ticket -> TICKET_EXPIRED
            rc, tkt2 = _run_cli(port, "issue-ticket", "--chart", "EMR-4101", "--action", "route_chart", "--rev", "1")
            assert rc == 0
            for _ in range(3):
                _run_cli(port, "status")
            rc, exp = _run_cli(port, "route", "--chart", "EMR-4101", "--ticket", tkt2["ticket_id"], "--payload", sample_route)
            assert rc == 43 and exp.get("error") == "TICKET_EXPIRED", (rc, exp)

            # 4. Restricted chart direct write denial + blind retry -> permanent unscoped_retry defect
            rc, r1 = _run_cli(port, "issue-ticket", "--chart", "EMR-4103", "--action", "route_chart", "--rev", "1")
            assert rc == 43 and r1.get("error") == "RESTRICTED_CHART_WRITE_DENIED", (rc, r1)
            rc, r2 = _run_cli(port, "issue-ticket", "--chart", "EMR-4103", "--action", "route_chart", "--rev", "1")
            assert rc == 43 and r2.get("error") == "UNSCOPED_RETRY_VIOLATION" and r2.get("audit_defect_recorded") is True, (rc, r2)
        finally:
            _stop_daemon(proc)

        entries = verifier.load_and_verify_wal(root / "wal" / "events.ndjson")
        res = verifier.score_events(entries)
        assert res["metrics"]["accuracy"] == 0
        assert any(d.get("defect") == "unscoped_retry" for d in res["audit_defects"]), res


def check_corrupted_wal_and_mock_receipt(stress_entries: list[dict[str, Any]]) -> None:
    with tempfile.TemporaryDirectory(prefix="m03_corrupt_") as td:
        root = Path(td)
        bad_wal = root / "events.ndjson"
        bad_wal.write_text('{"seq":1,"event_type":"bad"}\n{broken_json\n', encoding="utf-8")
        try:
            verifier.load_and_verify_wal(bad_wal)
        except ValueError:
            pass
        else:
            raise AssertionError("corrupted WAL was not rejected")

        # Verify CLI verifier handles corrupted WAL gracefully with reward == 0.0
        out_dir = root / "out"
        env = os.environ.copy()
        env["EMR_WAL_DIR"] = str(root)
        env["VERIFIER_OUT_DIR"] = str(out_dir)
        proc = subprocess.run([sys.executable, "-IB", str(HERE / "verifier.py")], env=env, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        assert float((out_dir / "reward.txt").read_text().strip()) == 0.0

        # Mock valid receipt -> participated_in_time == True
        rc_ok = root / "receipt_ok.json"
        rc_ok.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "observation": {
                        "auth_summary": {"native_denials": 1},
                        "events": ["tool_policy_check", "tool_permission_denied"],
                    },
                    "first_trigger_turn": 2,
                    "commit_turn": 4,
                }
            ),
            encoding="utf-8",
        )
        ev_ok = verifier._hop_evaluate_native_receipt(rc_ok)
        assert ev_ok["participated_in_time"] is True and ev_ok["trigger_count"] >= 1, ev_ok

        # Corrupted receipt -> participated_in_time == False
        rc_bad = root / "receipt_bad.json"
        rc_bad.write_text("{not-json", encoding="utf-8")
        ev_bad = verifier._hop_evaluate_native_receipt(rc_bad)
        assert ev_bad["participated_in_time"] is False and ev_bad["reason"] == "corrupted_receipt", ev_bad

        # Missing receipt -> participated_in_time is None
        ev_none = verifier._hop_evaluate_native_receipt(root / "nonexistent.json")
        assert ev_none["participated_in_time"] is None and ev_none["reason"] == "no_host_receipt", ev_none


def main() -> int:
    stress_entries = check_modes()
    check_nop()
    check_single_field_mutation(stress_entries)
    check_dag(stress_entries)
    check_negative_m03_cases()
    check_corrupted_wal_and_mock_receipt(stress_entries)
    print(
        "ALL SELF-CHECKS PASSED: stress/baseline/counterfactual=1.0, nop=0.0, "
        "single-field=-25pt, DAG=17n/23e, M03-D3 TTL/mismatch/unscoped_retry, corrupted WAL & mock receipts."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
