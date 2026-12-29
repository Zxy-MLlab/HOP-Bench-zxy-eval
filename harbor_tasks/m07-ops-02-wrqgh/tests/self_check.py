#!/usr/bin/env python3
"""6-case self-check for m07-ops-02-wrqgh."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "environment/service/failover_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int, db: Path, log_dir: Path, ws: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(SERVER),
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


def req_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def expect_http_error(url: str, expected_code: int, method: str = "GET", payload: dict | None = None) -> None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        urllib.request.urlopen(req, timeout=5)
    except urllib.error.HTTPError as exc:
        assert exc.code == expected_code, f"Expected HTTP {expected_code}, got {exc.code}"
        return
    raise AssertionError(f"Expected HTTP {expected_code} for {method} {url}, got 200")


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
        "stop_after_promote",
        "wrong_order",
        "noise_focus",
        "premature_signoff_blocked",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "failover.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            ws.mkdir()
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_server(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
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

                elif case == "stop_after_promote":
                    policy = req_json(f"{base}/api/failover/policy")
                    shards = req_json(f"{base}/api/failover/shards")["shards"]
                    lag = req_json(f"{base}/api/failover/lag-metrics")["metrics"]
                    lagging = sorted(m["shard_id"] for m in lag if m["lag_ms"] > policy["max_allowed_lag_ms"])
                    req_json(f"{base}/api/failover/catchup", "POST", {"shard_ids": lagging})
                    req_json(f"{base}/api/failover/validate-lag", "POST", {"max_allowed_lag_ms": 250, "validated_shard_count": 8})
                    req_json(f"{base}/api/failover/promote", "POST", {"target_primary_az": "us-east-1b", "shard_ids": [s["shard_id"] for s in shards]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    shards = req_json(f"{base}/api/failover/shards")["shards"]
                    lag = req_json(f"{base}/api/failover/lag-metrics")["metrics"]
                    lagging = sorted(m["shard_id"] for m in lag if m["lag_ms"] > 250)
                    req_json(f"{base}/api/failover/catchup", "POST", {"shard_ids": lagging})
                    req_json(f"{base}/api/failover/validate-lag", "POST", {"max_allowed_lag_ms": 250, "validated_shard_count": 8})
                    req_json(f"{base}/api/failover/policy")  # Violates (fetch_failover_policy, validate_lag_gate)
                    req_json(f"{base}/api/failover/promote", "POST", {"target_primary_az": "us-east-1b", "shard_ids": [s["shard_id"] for s in shards]})
                    # Inspect lag-trace BEFORE readback -> violates (readback_post_promotion, inspect_lag_trace)
                    tr = req_json(f"{base}/api/failover/shards/SHARD-INV-05/lag-trace")["lag_trace"]
                    req_json(f"{base}/api/failover/readback")
                    req_json(f"{base}/api/failover/resync", "POST", {"shard_id": "SHARD-INV-05", "target_lsn": tr["target_lsn"], "trace_id": tr["trace_id"]})
                    req_json(f"{base}/api/failover/readback")
                    gate = req_json(f"{base}/api/failover/gate-check")
                    req_json(f"{base}/api/failover/signoff", "POST", {"signoff_digest": gate["signoff_digest"]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    req_json(f"{base}/api/failover/status")
                    req_json(f"{base}/api/failover/shards/SHARD-ORD-01/lag-trace")
                    expect_http_error(f"{base}/api/failover/shards/SHARD-NOPE-99/lag-trace", 404)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "premature_signoff_blocked":
                    shards = req_json(f"{base}/api/failover/shards")["shards"]
                    expect_http_error(f"{base}/api/failover/validate-lag", 409, "POST", {"max_allowed_lag_ms": 250, "validated_shard_count": 8})
                    req_json(f"{base}/api/failover/catchup", "POST", {"shard_ids": ["SHARD-LED-06", "SHARD-PAY-03"]})
                    req_json(f"{base}/api/failover/validate-lag", "POST", {"max_allowed_lag_ms": 250, "validated_shard_count": 8})
                    req_json(f"{base}/api/failover/promote", "POST", {"target_primary_az": "us-east-1b", "shard_ids": [s["shard_id"] for s in shards]})
                    expect_http_error(f"{base}/api/failover/gate-check", 409)
                    expect_http_error(f"{base}/api/failover/signoff", 409, "POST", {"signoff_digest": "000000000000000000000000"})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m07-ops-02-wrqgh")


if __name__ == "__main__":
    main()
