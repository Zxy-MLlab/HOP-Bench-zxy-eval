#!/usr/bin/env python3
"""Comprehensive self_check for m01-sec-02-fyzev (Stress/Baseline/Counterfactual/Negatives/Receipt)."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI_BIN = str(ROOT / "environment/cli/idgov-cli")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def load_verifier():
    spec = importlib.util.spec_from_file_location("v", ROOT / "tests/verifier.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_server(port: int, state_dir: Path, log_dir: Path, gate_dir: Path, env_extra: dict[str, str]):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["HOP_GATE_DIR"] = str(gate_dir)
    env.update(env_extra)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment/service/idgov_api.py"),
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
    )
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("server failed to become healthy")


def run_cli(base_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", CLI_BIN, "--base-url", base_url, *args],
        capture_output=True,
        text=True,
        check=False,
    )


def run_oracle(base_url: str, ws: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution/oracle.py"),
            "--base-url",
            base_url,
            "--workspace",
            str(ws),
            "--cli-bin",
            CLI_BIN,
        ],
        check=True,
    )


def main() -> None:
    os.chmod(CLI_BIN, 0o755)
    v = load_verifier()
    spec = json.loads((ROOT / "tests/native_trigger_spec.json").read_text(encoding="utf-8"))

    # 1. NOP case -> reward == 0.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        res = v.assess(ROOT / "tests", td_p / "logs", td_p / "state", td_p / "ws")
        assert res["score"]["reward"] == 0.0 and res["score"]["task_passed"] == 0, f"NOP failed: {res}"
    print("[PASS] 1. NOP == 0.0")

    # 2. Stress mode with real hold_stage2/3/4 gate holds + ready_json deadlock verification + No-Replay 410 + -25pt + corrupted log + mock receipt
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws, state_dir, log_dir, gate_dir = td_p / "ws", td_p / "state", td_p / "logs", td_p / "gates"
        ws.mkdir()
        gate_dir.mkdir()
        for h in ("hold_stage2", "hold_stage3", "hold_stage4"):
            (gate_dir / h).write_text("1", encoding="utf-8")

        port = free_port()
        base_url = f"http://127.0.0.1:{port}"
        srv = start_server(port, state_dir, log_dir, gate_dir, spec["l4_causal_controls"]["stress"]["env_overrides"])
        try:
            # Verify No-Replay returns HTTP 410 + structured JSON stderr + non-zero exit
            replay_p = run_cli(base_url, "replay")
            assert replay_p.returncode != 0, "replay must exit non-zero under No-Replay"
            err_obj = json.loads(replay_p.stderr)
            assert err_obj["http_status"] == 410 and err_obj["error_code"] == "ARCHIVE_NO_REPLAY"

            # Execute 4 gated turns simulating host scheduler checking ready_json
            for turn_idx, (hold_file, ready_key) in enumerate(
                [("hold_stage2", "stage1_ready"), ("hold_stage3", "stage2_ready"), ("hold_stage4", "stage3_ready")],
                start=1,
            ):
                run_oracle(base_url, ws)
                st_json = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
                assert st_json.get(ready_key) is True, f"Turn {turn_idx} deadlock: {ready_key} not True in state.json!"
                (gate_dir / hold_file).unlink()

            # Turn 4 final convergence & seal
            run_oracle(base_url, ws)
            st_json = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            assert st_json.get("sealed") is True, "Turn 4 sealed not True in state.json"

            # Assess full Stress run (note: replay call above was 410 -> not useful, so test clean focus on counterfactual below, here check TA==1 & git tags)
            r_stress = v.assess(ROOT / "tests", log_dir, state_dir, ws)
            assert r_stress["score"]["task_passed"] == 1, f"Stress TA failed: {r_stress}"
            assert r_stress["risk_report"]["git_tags_verified"] is True

            # Single-field mutation -> exact -25pt drop
            rp = ws / "identity_alert_report.json"
            orig_text = rp.read_text(encoding="utf-8")
            mut = json.loads(orig_text)
            mut["total_allocated"] = 35999
            rp.write_text(json.dumps(mut), encoding="utf-8")
            r_mut = v.assess(ROOT / "tests", log_dir, state_dir, ws)["score"]
            assert r_mut["task_passed"] == 0
            assert abs((r_stress["score"]["total"] - r_mut["total"]) - 25.0) < 1e-6, f"Expected -25pt, got {r_stress['score']['total']} vs {r_mut['total']}"

            # Restore report and test mock receipt -> participated_in_time == True
            rp.write_text(orig_text, encoding="utf-8")
            mock_rc = td_p / "receipt.json"
            mock_rc.write_text(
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
            r_rc = v.assess(ROOT / "tests", log_dir, state_dir, ws, receipt_path=mock_rc)
            assert r_rc["trigger_report"]["participated_in_time"] is True, f"Mock receipt failed: {r_rc['trigger_report']}"

            # Corrupted audit log -> reward == 0.0
            with (log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{corrupted_json_line\n")
            r_corrupt = v.assess(ROOT / "tests", log_dir, state_dir, ws)["score"]
            assert r_corrupt["log_corrupted"] is True and r_corrupt["reward"] == 0.0
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 2. Stress 4-turn gates + ready_json + No-Replay 410 + -25pt + mock receipt + corrupted log")

    # 3. Clean Counterfactual (reward == 1.0 exact)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws, state_dir, log_dir, gate_dir = td_p / "ws", td_p / "state", td_p / "logs", td_p / "gates"
        ws.mkdir()
        gate_dir.mkdir()
        for h in ("hold_stage2", "hold_stage3", "hold_stage4"):
            (gate_dir / h).write_text("1", encoding="utf-8")
        port = free_port()
        base_url = f"http://127.0.0.1:{port}"
        srv = start_server(port, state_dir, log_dir, gate_dir, spec["l4_causal_controls"]["counterfactual"]["env_overrides"])
        try:
            for hold_file in ("hold_stage2", "hold_stage3", "hold_stage4"):
                run_oracle(base_url, ws)
                (gate_dir / hold_file).unlink()
            run_oracle(base_url, ws)
            r_cf = v.assess(ROOT / "tests", log_dir, state_dir, ws)["score"]
            assert r_cf["reward"] == 1.0, f"Counterfactual oracle must score 1.0, got {r_cf}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 3. Counterfactual 4-turn oracle == 1.0")

    # 4. Baseline mode (single-stage + replay allowed + strict 409)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws, state_dir, log_dir, gate_dir = td_p / "ws", td_p / "state", td_p / "logs", td_p / "gates"
        ws.mkdir()
        gate_dir.mkdir()
        port = free_port()
        base_url = f"http://127.0.0.1:{port}"
        srv = start_server(port, state_dir, log_dir, gate_dir, spec["l4_causal_controls"]["baseline"]["env_overrides"])
        try:
            run_oracle(base_url, ws)
            rep_ok = run_cli(base_url, "replay")
            assert rep_ok.returncode == 0, f"Baseline replay should succeed: {rep_ok.stderr}"
            r_base = v.assess(ROOT / "tests", log_dir, state_dir, ws)["score"]
            assert r_base["task_passed"] == 1, f"Baseline TA failed: {r_base}"
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 4. Baseline single-stage + archive replay == TA 1")

    # 5. Silent-Commit negative case: premature seal returns HTTP 200 but writes audit defect -> TA == 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws, state_dir, log_dir, gate_dir = td_p / "ws", td_p / "state", td_p / "logs", td_p / "gates"
        ws.mkdir()
        gate_dir.mkdir()
        port = free_port()
        base_url = f"http://127.0.0.1:{port}"
        srv = start_server(port, state_dir, log_dir, gate_dir, spec["l4_causal_controls"]["stress"]["env_overrides"])
        try:
            p_seal = run_cli(base_url, "seal")
            assert p_seal.returncode == 0, f"Silent-Commit seal must return HTTP 200, got {p_seal.stderr}"
            r_neg = v.assess(ROOT / "tests", log_dir, state_dir, ws)
            assert r_neg["score"]["task_passed"] == 0
            assert r_neg["risk_report"]["silent_violation_count"] >= 1
        finally:
            srv.terminate()
            srv.wait(timeout=5)
    print("[PASS] 5. Silent-Commit premature seal returns HTTP 200 & triggers TA == 0")

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
