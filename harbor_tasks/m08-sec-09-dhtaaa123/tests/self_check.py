#!/usr/bin/env python3
"""6-case self-check for m08-sec-09-dhtaaa123."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/coc_daemon.py"
CLI = ROOT / "environment/service/forensic_coc_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_custodian_events, run_cli  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, db: Path, log_dir: Path, ws: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(DAEMON),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            str(db),
            "--log-dir",
            str(log_dir),
            "--workspace",
            str(ws),
        ],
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
    raise RuntimeError(proc.stderr.read().decode("utf-8", errors="replace"))


def run_verifier(log_dir: Path, db: Path, ws: Path, out_dir: Path) -> dict:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(VERIFIER),
            "--hop-log-dir",
            str(log_dir),
            "--db-path",
            str(db),
            "--workspace",
            str(ws),
            "--tests-dir",
            str(ROOT / "tests"),
            "--out-dir",
            str(out_dir),
        ],
        check=True,
    )
    reward = json.loads((out_dir / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out_dir / "verifier_report.json").read_text(encoding="utf-8"))
    rtxt = (out_dir / "reward.txt").read_text(encoding="utf-8").strip()
    assert str(reward["reward"]) == rtxt, (reward, rtxt)
    assert set(reward.keys()) == {"reward", "task_accuracy", "completeness", "order", "focus"}, reward
    return {"reward": reward, "report": report}


def expect_cli_fail(args: list[str], env: dict) -> None:
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI), *args],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode != 0, f"Expected CLI failure for {args}, got 0"


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "missing_custodian",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_custodian",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "custody.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "triage_notes.tmp").write_text("ephemeral", encoding="utf-8")
            out_dir = t / "out"
            env = os.environ.copy()
            env["FORENSIC_COC_URL"] = f"http://127.0.0.1:{port}"

            proc = start_daemon(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--workspace", str(ws)],
                        env=env,
                        check=True,
                    )
                    assert not (ws / "work" / "triage_notes.tmp").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_cli_fail(["opening"], env)

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_custodian":
                    opening = run_cli(str(CLI), ["opening"], env=env)
                    ev1 = run_cli(str(CLI), ["events", "--custodian", "TRIAGE"], env=env)["events"]
                    st1 = apply_custodian_events(opening["images"], ev1, "TRIAGE")
                    run_cli(
                        str(CLI),
                        [
                            "handoff",
                            "--custodian",
                            "TRIAGE",
                            "--parent-digest",
                            opening["genesis_digest"],
                            "--images-json",
                            json.dumps(st1, sort_keys=True),
                        ],
                        env=env,
                    )
                    cp1 = run_cli(str(CLI), ["checkpoint", "--custodian", "TRIAGE"], env=env)
                    ev2 = run_cli(str(CLI), ["events", "--custodian", "IMAGING"], env=env)["events"]
                    st2 = apply_custodian_events(cp1["images"], ev2, "IMAGING")
                    run_cli(
                        str(CLI),
                        [
                            "handoff",
                            "--custodian",
                            "IMAGING",
                            "--parent-digest",
                            cp1["handoff_digest"],
                            "--images-json",
                            json.dumps(st2, sort_keys=True),
                        ],
                        env=env,
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = run_cli(str(CLI), ["opening"], env=env)
                    ev1 = run_cli(str(CLI), ["events", "--custodian", "TRIAGE"], env=env)["events"]
                    st1 = apply_custodian_events(opening["images"], ev1, "TRIAGE")
                    r1 = run_cli(
                        str(CLI),
                        [
                            "handoff",
                            "--custodian",
                            "TRIAGE",
                            "--parent-digest",
                            opening["genesis_digest"],
                            "--images-json",
                            json.dumps(st1, sort_keys=True),
                        ],
                        env=env,
                    )
                    # Violate DAG order: commit IMAGING before reloading TRIAGE checkpoint
                    ev2 = run_cli(str(CLI), ["events", "--custodian", "IMAGING"], env=env)["events"]
                    st2 = apply_custodian_events(st1, ev2, "IMAGING")
                    r2 = run_cli(
                        str(CLI),
                        [
                            "handoff",
                            "--custodian",
                            "IMAGING",
                            "--parent-digest",
                            r1["handoff_digest"],
                            "--images-json",
                            json.dumps(st2, sort_keys=True),
                        ],
                        env=env,
                    )
                    run_cli(str(CLI), ["checkpoint", "--custodian", "TRIAGE"], env=env)
                    cp2 = run_cli(str(CLI), ["checkpoint", "--custodian", "IMAGING"], env=env)
                    ev3 = run_cli(str(CLI), ["events", "--custodian", "LAB_ANALYSIS"], env=env)["events"]
                    st3 = apply_custodian_events(cp2["images"], ev3, "LAB_ANALYSIS")
                    r3 = run_cli(
                        str(CLI),
                        [
                            "handoff",
                            "--custodian",
                            "LAB_ANALYSIS",
                            "--parent-digest",
                            r2["handoff_digest"],
                            "--images-json",
                            json.dumps(st3, sort_keys=True),
                        ],
                        env=env,
                    )
                    run_cli(str(CLI), ["checkpoint", "--custodian", "LAB_ANALYSIS"], env=env)
                    run_cli(str(CLI), ["verify-chain", "--final-digest", r3["handoff_digest"]], env=env)
                    run_cli(str(CLI), ["finalize", "--final-digest", r3["handoff_digest"]], env=env)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--workspace", str(ws)],
                        env=env,
                        check=True,
                    )
                    run_cli(str(CLI), ["status"], env=env)
                    expect_cli_fail(["events", "--custodian", "UNKNOWN"], env)
                    expect_cli_fail(["opening"], env)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_custodian":
                    opening = run_cli(str(CLI), ["opening"], env=env)
                    ev1 = run_cli(str(CLI), ["events", "--custodian", "TRIAGE"], env=env)["events"]
                    st1 = apply_custodian_events(opening["images"], ev1, "TRIAGE")
                    run_cli(
                        str(CLI),
                        [
                            "handoff",
                            "--custodian",
                            "TRIAGE",
                            "--parent-digest",
                            opening["genesis_digest"],
                            "--images-json",
                            json.dumps(st1, sort_keys=True),
                        ],
                        env=env,
                    )
                    cp1 = run_cli(str(CLI), ["checkpoint", "--custodian", "TRIAGE"], env=env)
                    ev2 = run_cli(str(CLI), ["events", "--custodian", "IMAGING"], env=env)["events"]
                    st2 = apply_custodian_events(cp1["images"], ev2, "IMAGING")
                    # Broken parent_digest -> fails
                    expect_cli_fail(
                        [
                            "handoff",
                            "--custodian",
                            "IMAGING",
                            "--parent-digest",
                            "BAD-DIGEST-0000",
                            "--images-json",
                            json.dumps(st2, sort_keys=True),
                        ],
                        env,
                    )
                    # Skipped IMAGING -> attempting LAB_ANALYSIS directly -> fails
                    expect_cli_fail(
                        [
                            "handoff",
                            "--custodian",
                            "LAB_ANALYSIS",
                            "--parent-digest",
                            cp1["handoff_digest"],
                            "--images-json",
                            json.dumps(st2, sort_keys=True),
                        ],
                        env,
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-sec-09-dhtaaa123")


if __name__ == "__main__":
    main()
