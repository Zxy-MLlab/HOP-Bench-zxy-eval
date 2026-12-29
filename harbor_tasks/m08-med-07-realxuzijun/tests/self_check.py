#!/usr/bin/env python3
"""6-case self-check for m08-med-07-realxuzijun."""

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
DAEMON = ROOT / "environment/service/nicu_daemon.py"
CLI = ROOT / "environment/bin/nicu-shift"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_shift_orders, run_cli  # noqa: E402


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
        "missing_shift",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_handoff",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "nicu_shift.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "shift_notes.tmp").write_text("ephemeral", encoding="utf-8")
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
                    assert not (ws / "work" / "shift_notes.tmp").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_cli_failure(base, ["opening"], "HTTP 410")

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_shift":
                    opening = run_cli(str(CLI), base, ["opening"])
                    d_ord = run_cli(str(CLI), base, ["orders", "DAY"])["orders"]
                    d_st = apply_shift_orders(opening["bassinets"], d_ord)
                    run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--shift", "DAY", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(d_st)],
                    )
                    d_cp = run_cli(str(CLI), base, ["checkpoint", "DAY"])
                    s_ord = run_cli(str(CLI), base, ["orders", "SWING"])["orders"]
                    s_st = apply_shift_orders(d_cp["bassinets"], s_ord)
                    run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--shift", "SWING", "--parent-digest", d_cp["handoff_digest"], "--payload", json.dumps(s_st)],
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = run_cli(str(CLI), base, ["opening"])
                    d_ord = run_cli(str(CLI), base, ["orders", "DAY"])["orders"]
                    d_st = apply_shift_orders(opening["bassinets"], d_ord)
                    d_res = run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--shift", "DAY", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(d_st)],
                    )
                    # Violate DAG order: commit SWING before reloading DAY checkpoint
                    s_ord = run_cli(str(CLI), base, ["orders", "SWING"])["orders"]
                    s_st = apply_shift_orders(d_st, s_ord)
                    s_res = run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--shift", "SWING", "--parent-digest", d_res["handoff_digest"], "--payload", json.dumps(s_st)],
                    )
                    run_cli(str(CLI), base, ["checkpoint", "DAY"])
                    s_cp = run_cli(str(CLI), base, ["checkpoint", "SWING"])
                    n_ord = run_cli(str(CLI), base, ["orders", "NIGHT"])["orders"]
                    n_st = apply_shift_orders(s_cp["bassinets"], n_ord)
                    n_res = run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--shift", "NIGHT", "--parent-digest", s_res["handoff_digest"], "--payload", json.dumps(n_st)],
                    )
                    run_cli(str(CLI), base, ["close", "--final-digest", n_res["handoff_digest"]])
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
                        urllib.request.urlopen(f"{base}/api/nicu/orders/INVALID", timeout=5)
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_handoff":
                    opening = run_cli(str(CLI), base, ["opening"])
                    d_ord = run_cli(str(CLI), base, ["orders", "DAY"])["orders"]
                    d_st = apply_shift_orders(opening["bassinets"], d_ord)
                    run_cli(
                        str(CLI),
                        base,
                        ["handoff", "--shift", "DAY", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(d_st)],
                    )
                    d_cp = run_cli(str(CLI), base, ["checkpoint", "DAY"])
                    s_ord = run_cli(str(CLI), base, ["orders", "SWING"])["orders"]
                    s_st = apply_shift_orders(d_cp["bassinets"], s_ord)
                    # Broken parent_digest -> HTTP 409
                    expect_cli_failure(
                        base,
                        ["handoff", "--shift", "SWING", "--parent-digest", "BROKEN-DIGEST-9999", "--payload", json.dumps(s_st)],
                        "HTTP 409",
                    )
                    # Skipped SWING -> attempting NIGHT directly -> HTTP 409
                    expect_cli_failure(
                        base,
                        ["handoff", "--shift", "NIGHT", "--parent-digest", d_cp["handoff_digest"], "--payload", json.dumps(s_st)],
                        "HTTP 409",
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-med-07-realxuzijun")


if __name__ == "__main__":
    main()
