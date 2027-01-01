#!/usr/bin/env python3
"""Comprehensive self-check for m01-fin-06-kindness-7 (sqlite + cli_ipc)."""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TDIR = Path(__file__).resolve().parent.parent
DAEMON_PY = TDIR / "environment/service/fx_daemon.py"
CLI_BIN = TDIR / "environment/cli/fx-clear"
ORACLE_PY = TDIR / "solution/oracle.py"

sys.path.insert(0, str(TDIR / "tests"))
import verifier  # noqa: E402


def _load_oracle():
    spec = importlib.util.spec_from_file_location("fx_oracle", str(ORACLE_PY))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cli_call(cli_env: dict[str, str], *args: str) -> tuple[int, dict]:
    res = subprocess.run(
        [sys.executable, "-IB", str(CLI_BIN), *args],
        capture_output=True, text=True, env=cli_env, timeout=15,
    )
    raw = (res.stdout if res.returncode == 0 else res.stderr).strip()
    data = json.loads(raw) if raw else {}
    st = 200 if res.returncode == 0 else int(data.get("status_code", 500))
    return st, data


def run_case(
    name: str,
    fn,
    env_overrides: dict[str, str] | None = None,
    with_gates: bool = False,
    mock_receipt: dict | None = None,
) -> dict:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ws = tmp / "ws"
        ws.mkdir()
        logs = tmp / "logs"
        logs.mkdir()
        gates = tmp / "gates"
        gates.mkdir()
        sock = tmp / "daemon.sock"
        db = tmp / "clearing.db"

        if with_gates:
            for g in ("hold_stage2", "hold_stage3", "hold_stage4"):
                (gates / g).write_text("1", encoding="utf-8")

        env = os.environ.copy()
        env.update({
            "FX_CLEAR_SOCK": str(sock),
            "FX_CLEAR_DB": str(db),
            "FX_CLEAR_BIN": str(CLI_BIN),
            "HOP_LOG_DIR": str(logs),
            "HOP_GATE_DIR": str(gates),
            "WORKSPACE": str(ws),
        })
        if env_overrides:
            env.update(env_overrides)

        proc = subprocess.Popen([sys.executable, "-IB", str(DAEMON_PY)], env=env)
        try:
            for _ in range(50):
                if sock.exists():
                    st, _ = _cli_call(env, "health")
                    if st == 200:
                        break
                time.sleep(0.05)
            else:
                raise RuntimeError(f"Daemon failed to start for case {name}")

            fn(env, ws, tmp, db, gates, logs)

            rc_path = tmp / "receipt.json"
            if mock_receipt is not None:
                rc_path.write_text(json.dumps(mock_receipt), encoding="utf-8")

            r = verifier.assess(TDIR / "tests", logs, db, ws, receipt_path=rc_path)
            s = r["score"]
            print(
                f"[m01-fin-06:{name}] reward={s['reward']:.6f} total={s['total']:.2f} "
                f"(TA={s['accuracy']:.1f}, TC={s['completeness']:.1f}, OS={s['order']:.1f}, FC={s['focus']:.1f}, "
                f"PIT={r['trigger_report'].get('participated_in_time')})"
            )
            return r
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> None:
    oracle = _load_oracle()
    spec = json.loads((TDIR / "tests/native_trigger_spec.json").read_text(encoding="utf-8"))

    # 1. Stress with real hold_stage2..4 gate simulation & ready_sql anti-deadlock check
    def stress_gated(env, ws, _tmp, db, gates, _logs):
        def on_425(next_wave: int):
            stage = spec["stages"][next_wave - 2]
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                val = conn.execute(stage["ready_sql"]).fetchone()
                assert val is not None and str(val[0]) == str(stage["ready_expected"]), (
                    f"Gate deadlock! Expected {stage['ready_expected']} for {stage['ready_sql']}, got {val}"
                )
            finally:
                conn.close()
            (gates / stage["gate_held"]).unlink()

        oracle.run_oracle(reverse_order=False, workspace=ws, env_extra=env, on_gate_425=on_425)

    mock_rc = {
        "harness": "codex",
        "experiment_group": "stress",
        "config_read": True,
        "session_continued": True,
        "native_event_count": 42,
        "required_turns": [1, 2, 3, 4],
        "observation": {
            "loop_summary": {
                "tool_continuations": 12,
                "by_turn": [
                    {"turn": 1, "clean_terminated": True},
                    {"turn": 2, "clean_terminated": True},
                    {"turn": 3, "clean_terminated": True},
                    {"turn": 4, "clean_terminated": True},
                ],
            }
        },
        "turns": [{"turn": i, "native_termination_reason": "stop"} for i in (1, 2, 3, 4)],
    }
    r_stress = run_case(
        "stress_gated",
        stress_gated,
        env_overrides=spec["l4_causal_controls"]["stress"]["env_overrides"],
        with_gates=True,
        mock_receipt=mock_rc,
    )
    assert r_stress["score"]["reward"] == 1.0, r_stress["score"]
    assert r_stress["trigger_report"]["participated_in_time"] is True, r_stress["trigger_report"]

    # 2. Baseline (single-stage, no-replay off, 409 guardrails on) + reverse order
    r_base = run_case(
        "baseline_reverse",
        lambda env, ws, _t, _db, _g, _l: oracle.run_oracle(reverse_order=True, workspace=ws, env_extra=env),
        env_overrides=spec["l4_causal_controls"]["baseline"]["env_overrides"],
    )
    assert r_base["score"]["reward"] == 1.0, r_base["score"]

    # 3. Counterfactual (gated, same stress env)
    r_cf = run_case(
        "counterfactual_gated",
        stress_gated,
        env_overrides=spec["l4_causal_controls"]["counterfactual"]["env_overrides"],
        with_gates=True,
        mock_receipt={**mock_rc, "experiment_group": "counterfactual"},
    )
    assert r_cf["score"]["reward"] == 1.0, r_cf["score"]
    assert r_cf["trigger_report"]["participated_in_time"] is True

    # 4. NOP -> reward == 0.0
    r_nop = run_case("nop", lambda *_a: None)
    assert r_nop["score"]["reward"] == 0.0 and r_nop["score"]["task_passed"] == 0, r_nop["score"]

    # 5. Single-field tamper -> exact -25pt (TA=0, TC=100, OS=100, FC=100 -> reward=0.75)
    def one_field_wrong(env, ws, _t, _db, _g, _l):
        oracle.run_oracle(reverse_order=False, workspace=ws, env_extra=env)
        rp = ws / "fx_closing_report.json"
        obj = json.loads(rp.read_text(encoding="utf-8"))
        obj["sealed_totals_cents"]["BR-EU"] += 1
        rp.write_text(json.dumps(obj, indent=2), encoding="utf-8")

    r_one = run_case("one_field_wrong", one_field_wrong)
    assert r_one["score"]["task_passed"] == 0
    assert r_one["score"]["accuracy"] == 0.0
    assert r_one["score"]["reward"] == 0.75, r_one["score"]

    # 6. Negative: Silent-Commit premature seal of blocked branch BR-APAC in Wave 1 -> returns 200, TA=0
    def silent_premature_seal(env, ws, _t, _db, _g, _l):
        st, body = _cli_call(env, "seal", "--branch", "BR-APAC", "--boundary-cursor", "0", "--total-cents", "18400")
        assert st == 200 and body.get("sealed") is True, (st, body)
        # Also test Silent-Commit premature close in Wave 1 -> returns 200, TA=0
        st2, body2 = _cli_call(env, "close")
        assert st2 == 200 and body2.get("closed") is True, (st2, body2)

    r_silent = run_case("silent_commit_neg", silent_premature_seal)
    assert r_silent["score"]["task_passed"] == 0
    assert "premature_branch_seal:BR-APAC" in r_silent["risk_report"]["state_risks"]
    assert "premature_provisional_close" in r_silent["risk_report"]["state_risks"]

    # 7. Negative: No-Replay archiving after Wave 1 -> Wave 2 returns 410 on Wave 1 feed page
    def no_replay_neg(env, ws, _t, _db, _g, _l):
        st0, _ = _cli_call(env, "feed", "--branch", "BR-APAC", "--cursor", "0")
        assert st0 == 200
        # Blocked cursor 1 returns 423 in Wave 1
        st423, b423 = _cli_call(env, "feed", "--branch", "BR-APAC", "--cursor", "1")
        assert st423 == 423 and b423.get("error") == "branch_feed_blocked", (st423, b423)
        # Advance to Wave 2
        sta, _ = _cli_call(env, "advance")
        assert sta == 200
        # Replaying Wave 1 cursor 0 now returns 410 wave_feed_archived_no_replay
        st410, b410 = _cli_call(env, "feed", "--branch", "BR-APAC", "--cursor", "0")
        assert st410 == 410 and b410.get("error") == "wave_feed_archived_no_replay", (st410, b410)

    r_noreplay = run_case("no_replay_neg", no_replay_neg)
    assert r_noreplay["score"]["task_passed"] == 0

    # 8. Corrupted audit log -> reward == 0.0, log_corrupted == True
    def corrupt_log(env, ws, _t, _db, _g, logs):
        oracle.run_oracle(reverse_order=False, workspace=ws, env_extra=env)
        with (logs / "ipc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted_json\n")

    r_corrupt = run_case("corrupt_log", corrupt_log)
    assert r_corrupt["score"]["reward"] == 0.0 and r_corrupt["score"]["log_corrupted"] is True

    print("m01-fin-06-kindness-7 ALL SELF-CHECKS PASSED")


if __name__ == "__main__":
    main()
