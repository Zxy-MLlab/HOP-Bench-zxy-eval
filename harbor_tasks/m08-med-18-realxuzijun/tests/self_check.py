#!/usr/bin/env python3
"""6-case self-check for m08-med-18-realxuzijun."""

# Ensure environment/bin and environment/cli scripts are executable on Linux
def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / 'environment'
    for _sub in ('bin', 'cli'):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try: os.chmod(_f, 0o755)
                    except OSError: pass
_hop_chmod_bins()

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/bmt_daemon.py"
CLI = ROOT / "environment/bin/bmt-ledger"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_weekly_labs, run_cli  # noqa: E402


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


def expect_cli_failure(base_url: str, args: list[str], expected_substr: str) -> None:
    cmd = [sys.executable, "-B", str(CLI), "--url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode != 0, f"Expected CLI failure for {args}, got 0"
    assert expected_substr in proc.stderr, f"Expected '{expected_substr}' in stderr, got: {proc.stderr}"


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "missing_week",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_handoff",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "bmt_ledger.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "ward_scratch.tmp").write_text("ephemeral", encoding="utf-8")
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_daemon(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(ORACLE),
                            "--cli",
                            str(CLI),
                            "--base-url",
                            base,
                            "--workspace",
                            str(ws),
                        ],
                        check=True,
                    )
                    assert not (ws / "work" / "ward_scratch.tmp").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_cli_failure(base, ["opening"], "HTTP 410")

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_week":
                    opening = run_cli(str(CLI), base, ["opening"])
                    w1_labs = run_cli(str(CLI), base, ["labs", "WEEK_1"])["labs"]
                    w1_st = apply_weekly_labs(opening["patients"], w1_labs)
                    run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--week", "WEEK_1", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(w1_st)],
                    )
                    w1_snap = run_cli(str(CLI), base, ["snapshot", "WEEK_1"])
                    w2_labs = run_cli(str(CLI), base, ["labs", "WEEK_2"])["labs"]
                    w2_st = apply_weekly_labs(w1_snap["patients"], w2_labs)
                    run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--week", "WEEK_2", "--parent-digest", w1_snap["handoff_digest"], "--payload", json.dumps(w2_st)],
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = run_cli(str(CLI), base, ["opening"])
                    w1_labs = run_cli(str(CLI), base, ["labs", "WEEK_1"])["labs"]
                    w1_st = apply_weekly_labs(opening["patients"], w1_labs)
                    w1_res = run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--week", "WEEK_1", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(w1_st)],
                    )
                    # Violate DAG order: commit WEEK_2 before reloading WEEK_1 snapshot
                    w2_labs = run_cli(str(CLI), base, ["labs", "WEEK_2"])["labs"]
                    w2_st = apply_weekly_labs(w1_st, w2_labs)
                    w2_res = run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--week", "WEEK_2", "--parent-digest", w1_res["handoff_digest"], "--payload", json.dumps(w2_st)],
                    )
                    run_cli(str(CLI), base, ["snapshot", "WEEK_1"])
                    w2_snap = run_cli(str(CLI), base, ["snapshot", "WEEK_2"])
                    w3_labs = run_cli(str(CLI), base, ["labs", "WEEK_3"])["labs"]
                    w3_st = apply_weekly_labs(w2_snap["patients"], w3_labs)
                    w3_res = run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--week", "WEEK_3", "--parent-digest", w2_res["handoff_digest"], "--payload", json.dumps(w3_st)],
                    )
                    run_cli(str(CLI), base, ["seal", "--final-digest", w3_res["handoff_digest"]])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(ORACLE),
                            "--cli",
                            str(CLI),
                            "--base-url",
                            base,
                            "--workspace",
                            str(ws),
                        ],
                        check=True,
                    )
                    run_cli(str(CLI), base, ["status"])
                    expect_cli_failure(base, ["opening"], "HTTP 410")
                    try:
                        urllib.request.urlopen(f"{base}/api/bmt/labs/INVALID", timeout=5)
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_handoff":
                    opening = run_cli(str(CLI), base, ["opening"])
                    w1_labs = run_cli(str(CLI), base, ["labs", "WEEK_1"])["labs"]
                    w1_st = apply_weekly_labs(opening["patients"], w1_labs)
                    run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--week", "WEEK_1", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(w1_st)],
                    )
                    w1_snap = run_cli(str(CLI), base, ["snapshot", "WEEK_1"])
                    w2_labs = run_cli(str(CLI), base, ["labs", "WEEK_2"])["labs"]
                    w2_st = apply_weekly_labs(w1_snap["patients"], w2_labs)
                    # Broken parent_digest -> HTTP 409
                    expect_cli_failure(
                        base,
                        ["handoff", "--week", "WEEK_2", "--parent-digest", "BROKEN-DIGEST-9999", "--payload", json.dumps(w2_st)],
                        "HTTP 409",
                    )
                    # Skipped WEEK_2 -> attempting WEEK_3 directly -> HTTP 409
                    expect_cli_failure(
                        base,
                        ["handoff", "--week", "WEEK_3", "--parent-digest", w1_snap["handoff_digest"], "--payload", json.dumps(w2_st)],
                        "HTTP 409",
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-med-18-realxuzijun")


if __name__ == "__main__":
    main()
