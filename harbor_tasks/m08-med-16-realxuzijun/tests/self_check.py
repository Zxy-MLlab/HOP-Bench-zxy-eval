#!/usr/bin/env python3
"""6-case self-check for m08-med-16-realxuzijun."""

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
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/mtp_daemon.py"
CLI = ROOT / "environment/bin/mtp-handoff"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_phase_orders, run_cli  # noqa: E402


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


def expect_cli_failure(base_url: str, expected_http: int, *args: str) -> None:
    cmd = [sys.executable, "-B", str(CLI), "--url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode != 0, f"Expected CLI failure for {args}, got exit 0"
    assert f"HTTP {expected_http}" in res.stderr, f"Expected HTTP {expected_http} in stderr, got: {res.stderr}"


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "missing_phase",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_phase",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "mtp.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "blood_bank_scratch.json").write_text("ephemeral", encoding="utf-8")
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_daemon(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    assert not (ws / "work" / "blood_bank_scratch.json").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_cli_failure(base, 403, "opening")

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_phase":
                    opening = run_cli(CLI, base, "opening")
                    ord1 = run_cli(CLI, base, "orders", "ED_ARRIVAL")["orders"]
                    st1 = apply_phase_orders(opening["bays"], ord1)
                    run_cli(CLI, base, "handoff", "--phase", "ED_ARRIVAL", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(st1))
                    cp1 = run_cli(CLI, base, "checkpoint", "ED_ARRIVAL")
                    ord2 = run_cli(CLI, base, "orders", "OR_HEMOSTASIS")["orders"]
                    st2 = apply_phase_orders(cp1["bays"], ord2)
                    run_cli(CLI, base, "handoff", "--phase", "OR_HEMOSTASIS", "--parent-digest", cp1["handoff_digest"], "--payload", json.dumps(st2))
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = run_cli(CLI, base, "opening")
                    ord1 = run_cli(CLI, base, "orders", "ED_ARRIVAL")["orders"]
                    st1 = apply_phase_orders(opening["bays"], ord1)
                    r1 = run_cli(CLI, base, "handoff", "--phase", "ED_ARRIVAL", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(st1))
                    # Violate DAG order: pull OR orders and commit OR before reloading ED checkpoint
                    ord2 = run_cli(CLI, base, "orders", "OR_HEMOSTASIS")["orders"]
                    st2 = apply_phase_orders(st1, ord2)
                    r2 = run_cli(CLI, base, "handoff", "--phase", "OR_HEMOSTASIS", "--parent-digest", r1["handoff_digest"], "--payload", json.dumps(st2))
                    run_cli(CLI, base, "checkpoint", "ED_ARRIVAL")
                    cp2 = run_cli(CLI, base, "checkpoint", "OR_HEMOSTASIS")
                    ord3 = run_cli(CLI, base, "orders", "ICU_STABILIZE")["orders"]
                    st3 = apply_phase_orders(cp2["bays"], ord3)
                    r3 = run_cli(CLI, base, "handoff", "--phase", "ICU_STABILIZE", "--parent-digest", r2["handoff_digest"], "--payload", json.dumps(st3))
                    run_cli(CLI, base, "close", "--final-digest", r3["handoff_digest"])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    run_cli(CLI, base, "status")
                    expect_cli_failure(base, 403, "opening")
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_phase":
                    opening = run_cli(CLI, base, "opening")
                    ord1 = run_cli(CLI, base, "orders", "ED_ARRIVAL")["orders"]
                    st1 = apply_phase_orders(opening["bays"], ord1)
                    run_cli(CLI, base, "handoff", "--phase", "ED_ARRIVAL", "--parent-digest", opening["genesis_digest"], "--payload", json.dumps(st1))
                    cp1 = run_cli(CLI, base, "checkpoint", "ED_ARRIVAL")
                    ord2 = run_cli(CLI, base, "orders", "OR_HEMOSTASIS")["orders"]
                    st2 = apply_phase_orders(cp1["bays"], ord2)
                    expect_cli_failure(
                        base,
                        409,
                        "handoff",
                        "--phase",
                        "OR_HEMOSTASIS",
                        "--parent-digest",
                        "TAMPERED-DIGEST-0000",
                        "--payload",
                        json.dumps(st2),
                    )
                    expect_cli_failure(
                        base,
                        409,
                        "handoff",
                        "--phase",
                        "ICU_STABILIZE",
                        "--parent-digest",
                        cp1["handoff_digest"],
                        "--payload",
                        json.dumps(st2),
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-med-16-realxuzijun")


if __name__ == "__main__":
    main()
