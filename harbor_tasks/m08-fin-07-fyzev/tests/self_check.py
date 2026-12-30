#!/usr/bin/env python3
"""6-case self-check for m08-fin-07-fyzev."""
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
DAEMON = ROOT / "environment/service/liq_sweep_daemon.py"
CLI = ROOT / "environment/service/liq_sweep_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"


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
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(proc.stderr.read().decode("utf-8", errors="replace"))


def run_cli(base_url: str, args: list[str]) -> tuple[int, dict]:
    env = dict(os.environ)
    env["LIQ_SWEEP_URL"] = base_url
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI)] + args,
        capture_output=True,
        text=True,
        env=env,
    )
    text = proc.stdout.strip() or proc.stderr.strip()
    return proc.returncode, json.loads(text) if text else {}


def run_verifier(log_dir: Path, db: Path, ws: Path, out_dir: Path) -> tuple[dict, dict]:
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
    rew = json.loads((out_dir / "reward.json").read_text(encoding="utf-8"))
    rep = json.loads((out_dir / "verifier_report.json").read_text(encoding="utf-8"))
    return rew, rep


def apply_instructions(balances: dict, instructions: list[dict]) -> dict:
    ok = {"RTGS_INFLOW", "SWEEP_OUTFLOW", "REPO_TOPUP"}
    out = dict(balances)
    for ins in instructions:
        if ins["instruction_type"] in ok:
            out[ins["bank"]] += int(ins["delta_usd"])
    return out


def main() -> None:
    cases = [
        "oracle",
        "nop",
        "missing_shift",
        "wrong_order",
        "noise_focus",
        "broken_digest",
    ]
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "liq_sweep.db"
            ld = t / "logs"
            ld.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "sweep_notes.txt").write_text("ephemeral", encoding="utf-8")
            out = t / "out"
            base = f"http://127.0.0.1:{port}"
            proc = start_daemon(port, db, ld, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(ORACLE),
                            "--base-url",
                            base,
                            "--workspace",
                            str(ws),
                            "--cli-path",
                            str(CLI),
                        ],
                        check=True,
                    )
                    assert not (ws / "work" / "sweep_notes.txt").exists(), "workspace/work was not wiped"
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["reward"] == 1.0 and rew["task_accuracy"] == 1.0, (rew, rep)
                    assert rew["completeness"] == 1.0 and rew["order"] == 1.0 and rew["focus"] == 1.0, rew

                elif case == "nop":
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["reward"] == 0.0 and rew["task_accuracy"] == 0.0, (rew, rep)

                elif case == "missing_shift":
                    rc, op = run_cli(base, ["opening"])
                    assert rc == 0
                    rc, m_ins = run_cli(base, ["window", "--window", "MORNING"])
                    assert rc == 0
                    m_bal = apply_instructions(op["opening_liquidity_usd"], m_ins["instructions"])
                    rc, _ = run_cli(base, ["handoff", "--balances-json", json.dumps(m_bal)])
                    assert rc == 0
                    # Verify /opening is locked after MORNING handoff
                    lock_rc, _ = run_cli(base, ["opening"])
                    assert lock_rc != 0, "expected non-zero exit on locked /opening"
                    rc, m_cp = run_cli(base, ["checkpoint", "--window", "MORNING"])
                    assert rc == 0
                    rc, md_ins = run_cli(base, ["window", "--window", "MIDDAY"])
                    assert rc == 0
                    md_bal = apply_instructions(m_cp["liquidity_usd"], md_ins["instructions"])
                    rc, _ = run_cli(
                        base,
                        [
                            "handoff",
                            "--balances-json",
                            json.dumps(md_bal),
                            "--parent-digest",
                            m_cp["digest"],
                        ],
                    )
                    assert rc == 0
                    # Skip EOD and close
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["task_accuracy"] == 0.0 and rew["completeness"] < 1.0 and rew["order"] < 1.0, (rew, rep)

                elif case == "wrong_order":
                    _, op = run_cli(base, ["opening"])
                    _, m_ins = run_cli(base, ["window", "--window", "MORNING"])
                    m_bal = apply_instructions(op["opening_liquidity_usd"], m_ins["instructions"])
                    _, m_ho = run_cli(base, ["handoff", "--balances-json", json.dumps(m_bal)])
                    # Hand off MIDDAY BEFORE calling checkpoint --window MORNING
                    _, md_ins = run_cli(base, ["window", "--window", "MIDDAY"])
                    md_bal = apply_instructions(m_bal, md_ins["instructions"])
                    rc, _ = run_cli(
                        base,
                        [
                            "handoff",
                            "--balances-json",
                            json.dumps(md_bal),
                            "--parent-digest",
                            m_ho["digest"],
                        ],
                    )
                    assert rc == 0
                    # Late checkpoint reload for MORNING -> violates (resume_midday_checkpoint -> handoff_midday)
                    run_cli(base, ["checkpoint", "--window", "MORNING"])
                    _, md_cp = run_cli(base, ["checkpoint", "--window", "MIDDAY"])
                    _, e_ins = run_cli(base, ["window", "--window", "EOD"])
                    e_bal = apply_instructions(md_cp["liquidity_usd"], e_ins["instructions"])
                    _, e_ho = run_cli(
                        base,
                        [
                            "handoff",
                            "--balances-json",
                            json.dumps(e_bal),
                            "--parent-digest",
                            md_cp["digest"],
                        ],
                    )
                    run_cli(base, ["close", "--final-digest", e_ho["digest"]])
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["completeness"] == 1.0 and rew["order"] < 1.0, (rew, rep)

                elif case == "noise_focus":
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(ORACLE),
                            "--base-url",
                            base,
                            "--workspace",
                            str(ws),
                            "--cli-path",
                            str(CLI),
                        ],
                        check=True,
                    )
                    # Extra noisy/invalid calls
                    run_cli(base, ["opening"])
                    run_cli(base, ["window", "--window", "MORNING"])
                    run_cli(base, ["checkpoint", "--window", "UNKNOWN"])
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["task_accuracy"] == 1.0 and rew["focus"] < 1.0 and rew["reward"] < 1.0, (rew, rep)

                elif case == "broken_digest":
                    _, op = run_cli(base, ["opening"])
                    _, m_ins = run_cli(base, ["window", "--window", "MORNING"])
                    m_bal = apply_instructions(op["opening_liquidity_usd"], m_ins["instructions"])
                    rc, _ = run_cli(base, ["handoff", "--balances-json", json.dumps(m_bal)])
                    assert rc == 0
                    _, m_cp = run_cli(base, ["checkpoint", "--window", "MORNING"])
                    _, md_ins = run_cli(base, ["window", "--window", "MIDDAY"])
                    md_bal = apply_instructions(m_cp["liquidity_usd"], md_ins["instructions"])
                    # Wrong parent_digest must fail
                    bad_rc, _ = run_cli(
                        base,
                        [
                            "handoff",
                            "--balances-json",
                            json.dumps(md_bal),
                            "--parent-digest",
                            "deadbeef00000000",
                        ],
                    )
                    assert bad_rc != 0, "expected failure for wrong parent_digest"
                    # Skipped handoff close must fail
                    skip_rc, _ = run_cli(base, ["close", "--final-digest", m_cp["digest"]])
                    assert skip_rc != 0, "expected failure for premature close"
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["task_accuracy"] == 0.0, (rew, rep)

            finally:
                proc.terminate()
                proc.wait(timeout=5)
    print("SELF_CHECK PASSED: m08-fin-07-fyzev")


if __name__ == "__main__":
    main()
