#!/usr/bin/env python3
"""6-case self-check for m07-sec-17-kindness-7."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/pam_daemon.py"
CLI = ROOT / "environment/service/pam_cert_cli.py"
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
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(proc.stderr.read().decode("utf-8", errors="replace"))


def run_cli(base_url: str, args: list[str], expect_ok: bool = True) -> dict | str:
    res = subprocess.run(
        [sys.executable, "-B", str(CLI), "--base-url", base_url, *args],
        capture_output=True,
        text=True,
    )
    if expect_ok:
        assert res.returncode == 0, f"CLI failed: {res.stderr}"
        return json.loads(res.stdout)
    assert res.returncode != 0, f"Expected CLI failure for {args}, got 0"
    return res.stderr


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


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "stop_after_revoke",
        "wrong_order",
        "noise_focus",
        "premature_seal_blocked",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "pam_cert.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            ws.mkdir()
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_daemon(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--cli-path", str(CLI), "--workspace", str(ws)],
                        check=True,
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "stop_after_revoke":
                    brief = run_cli(base, ["brief"])
                    roles = run_cli(base, ["roles"])["roles"]
                    roster = run_cli(base, ["stale-grants"])
                    run_cli(base, ["verify-snapshot", "--campaign", brief["campaign_id"], "--baseline", brief["policy_baseline"], "--snapshot-sha256", roster["directory_snapshot_sha256"]])
                    run_cli(base, ["build-batch", "--payload", json.dumps({"campaign_id": brief["campaign_id"], "role_ids": [r["role_id"] for r in roles]})])
                    run_cli(base, ["revoke", "--campaign", brief["campaign_id"]])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    roles = run_cli(base, ["roles"])["roles"]
                    roster = run_cli(base, ["stale-grants"])
                    # Verify snapshot BEFORE fetching brief -> violates (fetch_campaign_brief, verify_directory_snapshot)
                    run_cli(base, ["verify-snapshot", "--campaign", "PAM-CERT-2026-Q2-SOX", "--baseline", "SOX-ITGC-PAM-v3.4", "--snapshot-sha256", roster["directory_snapshot_sha256"]])
                    brief = run_cli(base, ["brief"])
                    run_cli(base, ["build-batch", "--payload", json.dumps({"campaign_id": brief["campaign_id"], "role_ids": [r["role_id"] for r in roles]})])
                    run_cli(base, ["revoke", "--campaign", brief["campaign_id"]])
                    # Inspect role-sessions BEFORE directory-readback -> violates (readback_directory_initial, inspect_lingering_session)
                    sess = run_cli(base, ["role-sessions", "--role", "ROLE-CI-PROD-DEPLOYER"])["active_sessions"][0]
                    run_cli(base, ["directory-readback"])
                    run_cli(base, ["terminate-session", "--role", "ROLE-CI-PROD-DEPLOYER", "--session", sess["session_id"], "--auth-code", sess["kill_auth_code"]])
                    run_cli(base, ["directory-readback"])
                    run_cli(base, ["verify-tokens", "--campaign", brief["campaign_id"]])
                    run_cli(base, ["attest-owners", "--campaign", brief["campaign_id"]])
                    gate = run_cli(base, ["cert-gate"])
                    run_cli(base, ["seal", "--cert-digest", gate["cert_digest"]])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--cli-path", str(CLI), "--workspace", str(ws)],
                        check=True,
                    )
                    run_cli(base, ["status"])
                    run_cli(base, ["role-sessions", "--role", "ROLE-DB-PROD-ADMIN"])
                    run_cli(base, ["role-sessions", "--role", "ROLE-NOPE-99"], expect_ok=False)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "premature_seal_blocked":
                    brief = run_cli(base, ["brief"])
                    roles = run_cli(base, ["roles"])["roles"]
                    roster = run_cli(base, ["stale-grants"])
                    run_cli(base, ["verify-snapshot", "--campaign", brief["campaign_id"], "--baseline", brief["policy_baseline"], "--snapshot-sha256", roster["directory_snapshot_sha256"]])
                    run_cli(base, ["build-batch", "--payload", json.dumps({"campaign_id": brief["campaign_id"], "role_ids": [r["role_id"] for r in roles]})])
                    run_cli(base, ["revoke", "--campaign", brief["campaign_id"]])
                    err1 = run_cli(base, ["cert-gate"], expect_ok=False)
                    assert "HTTP 409" in err1, err1
                    err2 = run_cli(base, ["seal", "--cert-digest", "000000000000000000000000"], expect_ok=False)
                    assert "HTTP 409" in err2, err2
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m07-sec-17-kindness-7")


if __name__ == "__main__":
    main()
