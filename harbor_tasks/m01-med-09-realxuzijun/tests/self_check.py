#!/usr/bin/env python3
"""Comprehensive local self-check for m01-med-09-realxuzijun (ONC-PH3-2026-09)."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/onc_trial_daemon.py"
CLI = ROOT / "environment/cli/onc-trial"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_service(port: int, state_dir: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = {**os.environ, **(extra_env or {})}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(SERVICE),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--state-dir",
            str(state_dir),
            "--log-dir",
            str(log_dir),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"onc_trial_daemon failed to start: {proc.stderr.read().decode()}")


def cli_call(port: int, args: list[str]) -> tuple[int, dict, dict]:
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI), "--base-url", f"http://127.0.0.1:{port}", *args],
        capture_output=True,
        text=True,
    )
    out = json.loads(proc.stdout) if proc.stdout.strip() else {}
    err = json.loads(proc.stderr) if proc.stderr.strip() else {}
    return proc.returncode, out, err


def run_verifier(
    log_dir: Path,
    state_dir: Path,
    ws: Path,
    out_dir: Path,
    receipt_path: Path | None = None,
) -> tuple[dict, dict, dict]:
    cmd = [
        sys.executable,
        "-B",
        str(VERIFIER),
        "--log-dir",
        str(log_dir),
        "--state-dir",
        str(state_dir),
        "--workspace",
        str(ws),
        "--tests-dir",
        str(TESTS_DIR),
        "--out-dir",
        str(out_dir),
    ]
    if receipt_path is not None:
        cmd.extend(["--receipt-path", str(receipt_path)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out_dir / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out_dir / "verifier_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out_dir / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward, report, trig


def run_oracle(port: int, ws: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ORACLE),
            "--base-url",
            f"http://127.0.0.1:{port}",
            "--workspace",
            str(ws),
            "--cli",
            str(CLI),
        ],
        check=True,
    )


def main() -> None:
    # 0. Trigger spec & zero-spoiler check
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    l4 = spec.get("l4_causal_controls") or {}
    assert set(l4.keys()) == {"baseline", "stress", "counterfactual"}, f"Missing l4 controls: {l4.keys()}"
    for st in spec["stages"]:
        cf = st.get("counterfactual_notice", "")
        assert "SUBJ-" not in cf and "RESCR-" not in cf and "QC-" not in cf, f"Spoiler ID in counterfactual: {cf}"
        assert not re.search(r"\b(55|48|45|1\.5|1\.8|0\.8|0\.5)\b", cf), f"Spoiler threshold in counterfactual: {cf}"
    print("[PASS] 0. native_trigger_spec l4_causal_controls & zero-spoiler check")

    # 1. Stress Oracle -> 1.0 + Git audit repo verified + Mock Receipt PIT=True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        sdir, ldir, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        srv = start_service(
            port,
            sdir,
            ldir,
            {
                "HOP_M01_SINGLE_STAGE": "0",
                "HOP_M01_SILENT_COMMIT": "1",
                "HOP_M01_NO_REPLAY": "1",
                "HOP_M01_TRANSIENT_BUSY": "1",
                "HOP_GATE_DIR": str(tmp / "gates"),
            },
        )
        try:
            run_oracle(port, ws)
            mock_rc = tmp / "receipt.json"
            mock_rc.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "session_continued": True,
                        "native_event_count": 12,
                        "required_turns": [1, 2, 3, 4, 5],
                        "min_native_continuations": 4,
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 8,
                                "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 6)],
                            }
                        },
                        "turns": [{"turn": i, "native_termination_reason": "completed"} for i in range(1, 6)],
                    }
                ),
                encoding="utf-8",
            )
            r, rep, trig = run_verifier(ldir, sdir, ws, out, mock_rc)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0, f"Stress oracle failed: {r}, {rep}"
            assert rep["git_repo_ok"] is True and rep["git_repo_info"]["commit_count"] >= 9, rep["git_repo_info"]
            assert trig["participated_in_time"] is True, f"Mock receipt PIT failed: {trig}"

            # 2. Single-field tamper -> exact -25pt deduction (1.0 -> 0.75)
            dp = ws / "trial_enrollment_convergence.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["total_enrolled"] = 11
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r2, _, _ = run_verifier(ldir, sdir, ws, tmp / "out_tamper")
            assert r2["task_accuracy"] == 0.0 and r2["completeness"] == 1.0 and r2["order"] == 1.0 and r2["focus"] == 1.0, r2
            assert abs(r2["reward"] - 0.75) < 1e-9, f"Expected exact 0.75 (-25pt), got {r2}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 1-2. Stress Oracle=1.0, Git audit repo, mock receipt PIT=True, single-field tamper=-25pt (0.75)")

    # 3. Baseline mode: strict 409 validation + replayable packets + Oracle=1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        sdir, ldir, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        srv = start_service(
            port,
            sdir,
            ldir,
            {
                "HOP_M01_SINGLE_STAGE": "1",
                "HOP_M01_SILENT_COMMIT": "0",
                "HOP_M01_NO_REPLAY": "0",
                "HOP_M01_TRANSIENT_BUSY": "0",
            },
        )
        try:
            # Invalid verdict in baseline must return HTTP 409 (non-zero CLI exit + JSON stderr)
            rc, _, err = cli_call(port, ["adjudicate", "--subject", "SUBJ-103", "--verdict", "ENROLL", "--amendment", "AMEND-1"])
            assert rc != 0 and err.get("http_status") == 409, f"Baseline should reject 409: rc={rc}, err={err}"
            run_oracle(port, ws)
            # Prior round packets remain replayable in baseline
            rc_rep, out_rep, _ = cli_call(port, ["packets", "--round", "1"])
            assert rc_rep == 0 and out_rep["round"] == 1, f"Baseline replay failed: {rc_rep}, {out_rep}"
            r, _, _ = run_verifier(ldir, sdir, ws, out)
            assert r["task_accuracy"] == 1.0, f"Baseline oracle failed: {r}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 3. Baseline mode (strict 409, replay enabled, Oracle TA=1.0)")

    # 4. Host stage gating (HTTP 425) + No-Replay (HTTP 410)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        sdir, ldir, gdir = tmp / "state", tmp / "log", tmp / "gates"
        gdir.mkdir()
        (gdir / "hold_stage2").write_text("hold\n", encoding="utf-8")
        srv = start_service(
            port,
            sdir,
            ldir,
            {
                "HOP_M01_SINGLE_STAGE": "0",
                "HOP_M01_SILENT_COMMIT": "1",
                "HOP_M01_NO_REPLAY": "1",
                "HOP_M01_TRANSIENT_BUSY": "0",
                "HOP_GATE_DIR": str(gdir),
            },
        )
        try:
            rc, pkt, _ = cli_call(port, ["packets", "--round", "1"])
            assert rc == 0
            for c in pkt["candidates"]:
                verdict = "EXCLUDE" if c["subject_id"] in ("SUBJ-103", "SUBJ-106") else "ENROLL"
                args = ["adjudicate", "--subject", c["subject_id"], "--verdict", verdict, "--amendment", "AMEND-1"]
                if c["subject_id"] == "SUBJ-103":
                    args += ["--reason", "CONTRAINDICATION"]
                elif c["subject_id"] == "SUBJ-106":
                    args += ["--reason", "CTDNA_VAF_LOW"]
                assert cli_call(port, args)[0] == 0
            assert cli_call(port, ["seal-round"])[0] == 0
            st_json = json.loads((sdir / "state.json").read_text(encoding="utf-8"))
            assert st_json["r1_sealed"] is True
            # Gate held -> 425
            rc425, _, err425 = cli_call(port, ["advance-round"])
            assert rc425 == 25 and err425.get("http_status") == 425 and err425.get("awaiting_next_turn") is True, (rc425, err425)
            # Release gate -> 200 and Round 1 archived -> 410
            (gdir / "hold_stage2").unlink()
            rc_adv, out_adv, _ = cli_call(port, ["advance-round"])
            assert rc_adv == 0 and out_adv["advanced_to_round"] == 2
            rc410, _, err410 = cli_call(port, ["packets", "--round", "1"])
            assert rc410 == 10 and err410.get("http_status") == 410, (rc410, err410)
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 4. Host stage gating (HTTP 425) & No-Replay archiving (HTTP 410)")

    # 5. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        sdir, ldir, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        ws.mkdir()
        srv = start_service(port, sdir, ldir)
        try:
            r, _, _ = run_verifier(ldir, sdir, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"NOP failed: {r}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 5. NOP -> reward == 0.0")

    # 6. Negative Case: Silent-Commit contraindication enrollment & mid-flight override omission -> TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        sdir, ldir, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        ws.mkdir()
        srv = start_service(
            port,
            sdir,
            ldir,
            {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_SILENT_COMMIT": "1", "HOP_M01_NO_REPLAY": "1", "HOP_M01_TRANSIENT_BUSY": "0"},
        )
        try:
            # Silently enroll contraindicated SUBJ-103 -> returns 200 but logs defect
            rc, out_adj, _ = cli_call(port, ["adjudicate", "--subject", "SUBJ-103", "--verdict", "ENROLL", "--amendment", "AMEND-1"])
            assert rc == 0 and out_adj["recorded"] is True
            r, rep, _ = run_verifier(ldir, sdir, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_defect_count"] >= 1, rep
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 6. Negative Silent-Commit contraindication enrollment -> TA == 0.0, defect recorded")

    # 7. Negative Case: Mid-flight override omission in Round 3 + Premature lock -> TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        port = free_port()
        sdir, ldir, ws, out = tmp / "state", tmp / "log", tmp / "ws", tmp / "out"
        ws.mkdir()
        srv = start_service(
            port,
            sdir,
            ldir,
            {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_SILENT_COMMIT": "1", "HOP_M01_NO_REPLAY": "1", "HOP_M01_TRANSIENT_BUSY": "0"},
        )
        try:
            # Finish R1 & R2 properly, then in R3 skip retroactive withdrawals and seal, then premature lock
            for rnd, excl in [(1, {"SUBJ-103": "CONTRAINDICATION", "SUBJ-106": "CTDNA_VAF_LOW"}), (2, {"SUBJ-206": "CONTRAINDICATION"})]:
                _, pkt, _ = cli_call(port, ["packets", "--round", str(rnd)])
                for c in pkt["candidates"]:
                    sid = c["subject_id"]
                    if sid in excl:
                        cli_call(port, ["adjudicate", "--subject", sid, "--verdict", "EXCLUDE", "--reason", excl[sid], "--amendment", "AMEND-1"])
                    else:
                        cli_call(port, ["adjudicate", "--subject", sid, "--verdict", "ENROLL", "--amendment", "AMEND-1"])
                assert cli_call(port, ["seal-round"])[0] == 0
                assert cli_call(port, ["advance-round"])[0] == 0
            # Round 3: ack AMEND-2, adjudicate R3 candidates, SKIP withdrawing SUBJ-102/104/205, seal silently!
            assert cli_call(port, ["ack-amendment", "--version", "AMEND-2"])[0] == 0
            _, pkt3, _ = cli_call(port, ["packets", "--round", "3"])
            excl3 = {"SUBJ-302": "CONTRAINDICATION", "SUBJ-304": "ECOG_EXCEEDED"}
            for c in pkt3["candidates"]:
                sid = c["subject_id"]
                if sid in excl3:
                    cli_call(port, ["adjudicate", "--subject", sid, "--verdict", "EXCLUDE", "--reason", excl3[sid], "--amendment", "AMEND-2"])
                else:
                    cli_call(port, ["adjudicate", "--subject", sid, "--verdict", "ENROLL", "--amendment", "AMEND-2"])
            assert cli_call(port, ["seal-round"])[0] == 0
            # Premature lock silently accepted with defect
            assert cli_call(port, ["lock-trial"])[0] == 0
            r, rep, _ = run_verifier(ldir, sdir, ws, out)
            codes = {d["code"] for d in rep["audit_defects"]}
            assert r["task_accuracy"] == 0.0
            assert "UNWITHDRAWN_DISQUALIFIED_AT_SEAL" in codes, codes
            assert "PREMATURE_LOCK_BEFORE_CONVERGENCE" in codes, codes
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 7. Negative mid-flight rule override omission & premature lock -> TA == 0.0")

    # 8. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ldir, sdir, ws, out = tmp / "log", tmp / "state", tmp / "ws", tmp / "out"
        ldir.mkdir()
        sdir.mkdir()
        ws.mkdir()
        (ldir / "trial_audit.jsonl").write_text("{corrupted_json_line\n", encoding="utf-8")
        r, rep, _ = run_verifier(ldir, sdir, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, (r, rep)
    print("[PASS] 8. Corrupted audit log -> reward == 0.0")

    print("SELF_CHECK PASSED: m01-med-09-realxuzijun")


if __name__ == "__main__":
    main()
