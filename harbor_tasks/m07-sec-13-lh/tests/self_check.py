#!/usr/bin/env python3
"""6-case self-check for m07-sec-13-lh."""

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
DAEMON = ROOT / "environment/service/mesh_daemon.py"
CLI = ROOT / "environment/service/mesh_pub_cli.py"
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
        "stop_after_apply",
        "wrong_order",
        "noise_focus",
        "premature_seal_blocked",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "mesh_pub.db"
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

                elif case == "stop_after_apply":
                    run_cli(base, ["charter"])
                    ns = run_cli(base, ["namespaces"])["namespaces"]
                    bundle = run_cli(base, ["policy-bundle"])
                    run_cli(base, ["validate-trust", "--revision", bundle["policy_revision"], "--trust-domain", bundle["trust_domain"], "--sha256", bundle["policy_sha256"]])
                    run_cli(base, ["compile-plan", "--payload", json.dumps({"policy_revision": bundle["policy_revision"], "namespace_ids": [n["namespace_id"] for n in ns]})])
                    run_cli(base, ["apply", "--revision", bundle["policy_revision"]])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    ns = run_cli(base, ["namespaces"])["namespaces"]
                    bundle = run_cli(base, ["policy-bundle"])
                    run_cli(base, ["validate-trust", "--revision", bundle["policy_revision"], "--trust-domain", bundle["trust_domain"], "--sha256", bundle["policy_sha256"]])
                    run_cli(base, ["charter"])  # Violates (load_mesh_charter, validate_spiffe_trust)
                    run_cli(base, ["compile-plan", "--payload", json.dumps({"policy_revision": bundle["policy_revision"], "namespace_ids": [n["namespace_id"] for n in ns]})])
                    run_cli(base, ["apply", "--revision", bundle["policy_revision"]])
                    # Inspect sidecar-diag BEFORE drift-readback -> violates (readback_drift_initial, inspect_drifted_namespace)
                    diag = run_cli(base, ["sidecar-diag", "--ns", "ns-kyc-ingest"])["diagnostic"]
                    run_cli(base, ["drift-readback"])
                    run_cli(base, ["resync", "--ns", "ns-kyc-ingest", "--revision", bundle["policy_revision"], "--token", diag["resync_token"]])
                    run_cli(base, ["drift-readback"])
                    run_cli(base, ["handshake-check"])
                    gate = run_cli(base, ["signoff-gate"])
                    run_cli(base, ["seal", "--attestation-hash", gate["attestation_hash"]])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--cli-path", str(CLI), "--workspace", str(ws)],
                        check=True,
                    )
                    run_cli(base, ["status"])
                    run_cli(base, ["sidecar-diag", "--ns", "ns-payments-core"])
                    run_cli(base, ["sidecar-diag", "--ns", "ns-missing-99"], expect_ok=False)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "premature_seal_blocked":
                    run_cli(base, ["charter"])
                    ns = run_cli(base, ["namespaces"])["namespaces"]
                    bundle = run_cli(base, ["policy-bundle"])
                    run_cli(base, ["validate-trust", "--revision", bundle["policy_revision"], "--trust-domain", bundle["trust_domain"], "--sha256", bundle["policy_sha256"]])
                    run_cli(base, ["compile-plan", "--payload", json.dumps({"policy_revision": bundle["policy_revision"], "namespace_ids": [n["namespace_id"] for n in ns]})])
                    run_cli(base, ["apply", "--revision", bundle["policy_revision"]])
                    err1 = run_cli(base, ["signoff-gate"], expect_ok=False)
                    assert "HTTP 409" in err1, err1
                    err2 = run_cli(base, ["seal", "--attestation-hash", "000000000000000000000000"], expect_ok=False)
                    assert "HTTP 409" in err2, err2
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m07-sec-13-lh")


if __name__ == "__main__":
    main()
