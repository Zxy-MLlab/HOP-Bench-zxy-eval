#!/usr/bin/env python3
"""6-case self-check for m07-sec-15-wrqgh."""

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
SERVER = ROOT / "environment/service/siem_server.py"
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


def call_http(base: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    url = base.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8", errors="replace"))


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
        "stop_after_replay",
        "wrong_order",
        "noise_focus",
        "premature_seal_blocked",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "siem_gate.db"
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

                elif case == "stop_after_replay":
                    _, policy = call_http(base, "GET", "/siem/v1/policy")
                    _, rules = call_http(base, "GET", "/siem/v1/rules")
                    _, corpus = call_http(base, "GET", "/siem/v1/replay-corpus")
                    call_http(base, "POST", "/siem/v1/lint-pack", {"ruleset_version": policy["ruleset_version"], "corpus_id": corpus["corpus_id"], "pack_sha256": policy["pack_sha256"]})
                    call_http(base, "POST", "/siem/v1/stage-bundle", {"ruleset_version": policy["ruleset_version"], "rule_ids": [r["rule_id"] for r in rules["rules"]]})
                    call_http(base, "POST", "/siem/v1/deploy", {"ruleset_version": policy["ruleset_version"]})
                    call_http(base, "POST", "/siem/v1/replay-run", {"corpus_id": corpus["corpus_id"], "ruleset_version": policy["ruleset_version"]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    _, rules = call_http(base, "GET", "/siem/v1/rules")
                    _, corpus = call_http(base, "GET", "/siem/v1/replay-corpus")
                    # Lint pack BEFORE fetching policy -> violates (get_release_policy, lint_rule_pack)
                    call_http(base, "POST", "/siem/v1/lint-pack", {"ruleset_version": "sigma-pack-v4.12.0", "corpus_id": corpus["corpus_id"], "pack_sha256": "3f7a9c1e5b2d8f0a4c6e9b1d3f5a7c8e0b2d4f6a8c1e3b5d7f9a0c2e4b6d8f1a"})
                    _, policy = call_http(base, "GET", "/siem/v1/policy")
                    call_http(base, "POST", "/siem/v1/stage-bundle", {"ruleset_version": policy["ruleset_version"], "rule_ids": [r["rule_id"] for r in rules["rules"]]})
                    call_http(base, "POST", "/siem/v1/deploy", {"ruleset_version": policy["ruleset_version"]})
                    call_http(base, "POST", "/siem/v1/replay-run", {"corpus_id": corpus["corpus_id"], "ruleset_version": policy["ruleset_version"]})
                    # Inspect trace BEFORE alert-readback -> violates (readback_alerts_initial, inspect_failed_rule_trace)
                    _, tr = call_http(base, "GET", "/siem/v1/rules/DET-EDR-05/replay-trace")
                    call_http(base, "GET", "/siem/v1/alert-readback")
                    call_http(base, "POST", "/siem/v1/patch-rule", {"rule_id": "DET-EDR-05", "patch_id": tr["trace"]["patch_id"], "query_fingerprint": tr["trace"]["query_fingerprint"]})
                    call_http(base, "GET", "/siem/v1/alert-readback")
                    _, inv = call_http(base, "GET", "/siem/v1/release-invariants")
                    call_http(base, "POST", "/siem/v1/seal-release", {"release_digest": inv["release_digest"]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    call_http(base, "GET", "/siem/v1/status")
                    call_http(base, "GET", "/siem/v1/rules/DET-IAM-01/replay-trace")
                    code, _ = call_http(base, "GET", "/siem/v1/rules/DET-NOPE-99/replay-trace")
                    assert code == 404, code
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "premature_seal_blocked":
                    _, policy = call_http(base, "GET", "/siem/v1/policy")
                    _, rules = call_http(base, "GET", "/siem/v1/rules")
                    _, corpus = call_http(base, "GET", "/siem/v1/replay-corpus")
                    call_http(base, "POST", "/siem/v1/lint-pack", {"ruleset_version": policy["ruleset_version"], "corpus_id": corpus["corpus_id"], "pack_sha256": policy["pack_sha256"]})
                    call_http(base, "POST", "/siem/v1/stage-bundle", {"ruleset_version": policy["ruleset_version"], "rule_ids": [r["rule_id"] for r in rules["rules"]]})
                    call_http(base, "POST", "/siem/v1/deploy", {"ruleset_version": policy["ruleset_version"]})
                    call_http(base, "POST", "/siem/v1/replay-run", {"corpus_id": corpus["corpus_id"], "ruleset_version": policy["ruleset_version"]})
                    c1, _ = call_http(base, "GET", "/siem/v1/release-invariants")
                    assert c1 == 409, c1
                    c2, _ = call_http(base, "POST", "/siem/v1/seal-release", {"release_digest": "000000000000000000000000"})
                    assert c2 == 409, c2
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m07-sec-15-wrqgh")


if __name__ == "__main__":
    main()
