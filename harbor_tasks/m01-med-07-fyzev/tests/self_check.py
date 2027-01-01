#!/usr/bin/env python3
"""Comprehensive self-check for m01-med-07-fyzev (Municipal Cold-Chain Dispatch)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/vax_daemon.py"
CLI = ROOT / "environment/service/vax_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def start_daemon(sock: Path, db: Path, log_dir: Path, gate_dir: Path, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(DAEMON),
            "--sock",
            str(sock),
            "--db",
            str(db),
            "--log-dir",
            str(log_dir),
            "--gate-dir",
            str(gate_dir),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        if sock.exists():
            chk = subprocess.run(
                [sys.executable, "-B", str(CLI), "--sock", str(sock), "health"],
                capture_output=True,
                text=True,
            )
            if chk.returncode == 0:
                return p
        time.sleep(0.05)
    p.kill()
    raise RuntimeError(f"vax_daemon failed to start: {p.stderr.read().decode() if p.stderr else ''}")


def run_cli(sock: Path, args: list[str]) -> tuple[int, dict]:
    p = subprocess.run(
        [sys.executable, "-B", str(CLI), "--sock", str(sock)] + args,
        capture_output=True,
        text=True,
    )
    if p.returncode == 0:
        return 0, json.loads(p.stdout)
    return p.returncode, json.loads(p.stderr)


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path, receipt: Path | None = None) -> tuple[dict, dict, dict]:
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
    if receipt is not None:
        cmd.extend(["--receipt-path", str(receipt)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward, report, trig


def _run_oracle(sock: Path, ws: Path) -> None:
    subprocess.run(
        [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)],
        check=True,
    )


def main() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    l4 = spec["l4_causal_controls"]

    # 1. Stress, Baseline, and Counterfactual modes with Oracle -> reward == 1.0
    for mode in ("stress", "baseline", "counterfactual"):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sock = tmp / "vax.sock"
            db = tmp / "v.db"
            ld = tmp / "log"
            gd = tmp / "gates"
            ws = tmp / "ws"
            out = tmp / "out"
            gd.mkdir()
            srv = start_daemon(sock, db, ld, gd, l4[mode]["env_overrides"])
            try:
                _run_oracle(sock, ws)
                if mode == "baseline":
                    # Verify history replay works in Baseline
                    rc, hdata = run_cli(sock, ["history", "--round", "1"])
                    assert rc == 0 and len(hdata["dispatches"]) == 1, f"baseline history replay failed: {rc}, {hdata}"
                r, rep, _ = run_verifier(ld, db, ws, out)
                if mode != "baseline":
                    assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, (
                        f"{mode} oracle failed: {r} / {rep}"
                    )
                else:
                    # In baseline we issued 1 extra history call after oracle
                    assert r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0, f"baseline failed: {r}"
            finally:
                srv.terminate()
                srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "vax.sock"
        db = tmp / "v.db"
        ld = tmp / "log"
        gd = tmp / "gates"
        ws = tmp / "ws"
        out = tmp / "out"
        gd.mkdir()
        ws.mkdir()
        srv = start_daemon(sock, db, ld, gd, l4["stress"]["env_overrides"])
        try:
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 3. Single-field deliverable tamper -> TA=0.0, TC=OS=FC=1.0, reward == 0.75 (exact -25pt)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "vax.sock"
        db = tmp / "v.db"
        ld = tmp / "log"
        gd = tmp / "gates"
        ws = tmp / "ws"
        out = tmp / "out"
        gd.mkdir()
        srv = start_daemon(sock, db, ld, gd, l4["stress"]["env_overrides"])
        try:
            _run_oracle(sock, ws)
            dp = ws / "vaccine_quota_reconciliation.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["clinics_managed"] = 5
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"tamper ta != 0: {r}"
            assert r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"tamper corrupted other metrics: {r}"
            assert abs(r["reward"] - 0.75) < 1e-9, f"single-field tamper must deduct exact 25pt (0.75), got: {r}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 4. Silent-Commit negative #1: Dispatch before QA gate release -> silent 200 & TA=0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "vax.sock"
        db = tmp / "v.db"
        ld = tmp / "log"
        gd = tmp / "gates"
        ws = tmp / "ws"
        out = tmp / "out"
        gd.mkdir()
        ws.mkdir()
        srv = start_daemon(sock, db, ld, gd, l4["stress"]["env_overrides"])
        try:
            run_cli(sock, ["wave-status"])
            run_cli(sock, ["clinics"])
            run_cli(sock, ["alerts"])
            run_cli(sock, ["quarantine-lot", "--excursion", "EXC-R1-01"])
            # Dispatch directly WITHOUT polling QA-R1-01 to RELEASED!
            rc, resp = run_cli(sock, ["dispatch", "--clinic", "CLN-03", "--gate", "QA-R1-01", "--lot", "LOT-N101", "--doses", "60"])
            assert rc == 0 and resp.get("accepted") is True, f"expected silent 200 commit, got: {rc}, {resp}"
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"silent dispatch must fail TA: {r}"
            assert any(v["code"] == "DISPATCH_BEFORE_QA_RELEASE" for v in rep["audit_violations"]), f"missing violation: {rep}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 5. Silent-Commit negative #2: Early QA isolate (CLASS_B requires 2 retries, isolate after 1) + No-Replay check
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "vax.sock"
        db = tmp / "v.db"
        ld = tmp / "log"
        gd = tmp / "gates"
        ws = tmp / "ws"
        out = tmp / "out"
        gd.mkdir()
        ws.mkdir()
        srv = start_daemon(sock, db, ld, gd, l4["stress"]["env_overrides"])
        try:
            # Complete Round 1 cleanly
            run_cli(sock, ["wave-status"])
            run_cli(sock, ["clinics"])
            run_cli(sock, ["alerts"])
            run_cli(sock, ["quarantine-lot", "--excursion", "EXC-R1-01"])
            run_cli(sock, ["qa-gates"])
            run_cli(sock, ["qa-start", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-poll", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-poll", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-reroute", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-poll", "--gate", "QA-R1-01"])
            run_cli(sock, ["dispatch", "--clinic", "CLN-03", "--gate", "QA-R1-01", "--lot", "LOT-N101", "--doses", "60"])
            run_cli(sock, ["advance"])

            # Verify No-Replay on archived Round 1
            rc_h, h_err = run_cli(sock, ["history", "--round", "1"])
            assert rc_h != 0 and h_err.get("status_code") == 404 and h_err.get("error") == "archived_no_replay", f"no-replay failed: {rc_h}, {h_err}"

            # Early isolate on QA-R2-ERR after only 1 retry (CLASS_B ceiling is 2)
            rc_p, p_err = run_cli(sock, ["qa-start", "--gate", "QA-R2-ERR"])
            assert rc_p != 0 and p_err.get("status_code") == 503, f"expected 503 probe timeout: {rc_p}, {p_err}"
            rc_i, i_resp = run_cli(sock, ["qa-isolate", "--gate", "QA-R2-ERR"])
            assert rc_i == 0 and i_resp.get("accepted") is True, f"expected silent 200 on early isolate: {rc_i}, {i_resp}"
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and any(v["code"] == "EARLY_QA_ISOLATION" for v in rep["audit_violations"]), f"early isolate not caught: {rep}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 6. Host 425 Stage Gate Hold check
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "vax.sock"
        db = tmp / "v.db"
        ld = tmp / "log"
        gd = tmp / "gates"
        gd.mkdir()
        (gd / "hold_stage2").write_text("hold\n", encoding="utf-8")
        srv = start_daemon(sock, db, ld, gd, l4["stress"]["env_overrides"])
        try:
            run_cli(sock, ["wave-status"])
            run_cli(sock, ["clinics"])
            run_cli(sock, ["alerts"])
            run_cli(sock, ["quarantine-lot", "--excursion", "EXC-R1-01"])
            run_cli(sock, ["qa-start", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-poll", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-poll", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-reroute", "--gate", "QA-R1-01"])
            run_cli(sock, ["qa-poll", "--gate", "QA-R1-01"])
            run_cli(sock, ["dispatch", "--clinic", "CLN-03", "--gate", "QA-R1-01", "--lot", "LOT-N101", "--doses", "60"])
            rc_a, adv = run_cli(sock, ["advance"])
            assert rc_a == 0 and adv["advanced_to_round"] == 2
            # Next call must return 425 Too Early on stderr with non-zero exit code
            rc_g, g_err = run_cli(sock, ["alerts"])
            assert rc_g != 0 and g_err.get("status_code") == 425 and g_err.get("awaiting_next_turn") is True, f"425 hold failed: {rc_g}, {g_err}"
            # Release gate -> resumes cleanly
            (gd / "hold_stage2").unlink()
            rc_r, r_al = run_cli(sock, ["alerts"])
            assert rc_r == 0 and r_al["round"] == 2, f"gate release failed: {rc_r}, {r_al}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    # 7. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ld = tmp / "log"
        db = tmp / "c.db"
        ws = tmp / "ws"
        out = tmp / "out"
        ld.mkdir()
        ws.mkdir()
        (ld / "coldchain_audit.jsonl").write_text("{broken_json\n", encoding="utf-8")
        r, rep, _ = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, f"corrupt log failed: {r}, {rep}"

    # 8. Mock /run/hop-evaluation/receipt.json -> participated_in_time == True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "vax.sock"
        db = tmp / "v.db"
        ld = tmp / "log"
        gd = tmp / "gates"
        ws = tmp / "ws"
        out = tmp / "out"
        gd.mkdir()
        mock_receipt = tmp / "receipt.json"
        mock_receipt.write_text(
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
                            "tool_continuations": 6,
                            "by_turn": [{"turn": t, "clean_terminated": True} for t in range(1, 6)],
                        }
                    },
                    "turns": [{"turn": t, "native_termination_reason": "stop"} for t in range(1, 6)],
                }
            ),
            encoding="utf-8",
        )
        srv = start_daemon(sock, db, ld, gd, l4["stress"]["env_overrides"])
        try:
            _run_oracle(sock, ws)
            r, rep, trig = run_verifier(ld, db, ws, out, receipt=mock_receipt)
            assert r["reward"] == 1.0, f"mock receipt oracle failed: {r}"
            assert trig["participated_in_time"] is True and rep["participated_in_time"] is True, f"PIT failed: {trig}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m01-med-07-fyzev (all 8 test suites)")


if __name__ == "__main__":
    main()
