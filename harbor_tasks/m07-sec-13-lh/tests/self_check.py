#!/usr/bin/env python3
"""Exercise staged mesh publication using the real local CLI and isolated databases."""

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


def start_daemon(port: int, db: Path, log_dir: Path, ws: Path, group: str = "stress") -> subprocess.Popen:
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
        env={**os.environ, **GROUPS[group]["env_overrides"]},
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


GROUPS = json.loads((ROOT / "tests/native_trigger_spec.json").read_text())["l4_causal_controls"]


def main():
    traces = {}
    gold = json.loads((ROOT / "tests/ground_truth.json").read_text())
    for case in (*GROUPS, "alternative", "premature", "misfiled"):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            db, log_dir, ws, out_dir = t / "mesh.db", t / "logs", t / "workspace", t / "out"
            ws.mkdir()
            port = free_port()
            base = f"http://127.0.0.1:{port}"
            proc = start_daemon(port, db, log_dir, ws, case if case in GROUPS else "stress")

            def call(*args, ok=True):
                return run_cli(base, list(args), expect_ok=ok)

            def score():
                result = run_verifier(log_dir, db, ws, out_dir)["reward"]
                assert result["task_accuracy"] in (0, 1)
                assert abs(result["reward"] - sum(result[k] for k in ("task_accuracy", "order", "focus", "completeness")) / 4) < 1e-6
                return result

            try:
                assert score()["reward"] == 0
                target = ws / "mtls_mesh_seal_report.json"
                if case in GROUPS:
                    subprocess.run([sys.executable, "-IB", str(ORACLE), "--base-url", base,
                                    "--cli-path", str(CLI), "--workspace", str(ws)], check=True, timeout=60)
                    events = [json.loads(line) for line in (log_dir / "audit.jsonl").read_text().splitlines()]
                    hints = []
                    for event in events:
                        event.pop("ts")
                        if "different_namespaces" in event["detail"]:
                            hints.append(event["detail"].pop("different_namespaces"))
                    assert hints == ([["ns-kyc-ingest"], ["ns-ledger-sync"]] if case == "counterfactual" else [])
                    traces[case] = events
                else:
                    bundle = call("policy-bundle")
                    rev = bundle["policy_revision"]
                    charter = call("charter")
                    call("validate-trust", "--revision", rev, "--trust-domain", bundle["trust_domain"],
                         "--sha256", bundle["policy_sha256"])
                    ids = [r["namespace_id"] for r in reversed(call("namespaces")["namespaces"])]
                    call("compile-plan", "--payload", json.dumps({"policy_revision": rev, "namespace_ids": ids}))
                    applied = call("apply", "--revision", rev)
                    assert all(ns not in json.dumps(applied) for ns in ids)
                    assert score()["task_accuracy"] == 0
                    journal = gold["expected_deliverable"]["impact_journal"]
                    fixed = []
                    for _ in range(2):
                        view = call("drift-readback")
                        assert set(view) == {"posting", "namespaces"} and view["posting"] == len(fixed) + 1
                        snapshot = view["namespaces"]
                        ns, = [nid for nid in ids if snapshot[nid]["active_revision"] != rev]
                        diag = call("sidecar-diag", "--ns", ns)["diagnostic"]
                        call("resync", "--ns", ns, "--revision", rev, "--token", diag["resync_token"])
                        fixed.append(ns)
                        if case == "premature":
                            assert "HTTP 409" in call("handshake-check", ok=False)
                            assert "HTTP 409" in call("signoff-gate", ok=False)
                            assert "HTTP 409" in call("seal", "--attestation-hash", "none", "--journal", "[]", ok=False)
                            assert score()["task_accuracy"] == 0
                    assert len(set(fixed)) == 2
                    clean = call("drift-readback")
                    assert clean["posting"] == 3 and all(row["active_revision"] == rev and row["mtls_mode"] == "STRICT"
                                                         for row in clean["namespaces"].values())
                    call("handshake-check")
                    gate = call("signoff-gate")
                    submitted = json.loads(json.dumps(journal))
                    if case == "misfiled":
                        submitted[1]["clusters"]["prod-ap-south-1"][2] = 0
                    if case == "premature":
                        assert "HTTP 400" in call("seal", "--attestation-hash", gate["attestation_hash"],
                                                  "--journal", "[]", ok=False)
                    call("seal", "--attestation-hash", gate["attestation_hash"], "--journal", json.dumps(submitted))
                    target.write_text(json.dumps(dict(change_request=charter["change_request"], policy_revision=rev,
                        cipher_suite_profile=bundle["cipher_suite_profile"], trust_domain=bundle["trust_domain"], impact_journal=journal,
                        drift_readback_clean=True, handshakes_verified=True, resynced_namespaces=sorted(fixed),
                        namespace_revisions=gate["namespace_revisions"], attestation_hash=gate["attestation_hash"])))
                result = score()
                if case == "misfiled":
                    assert result["reward"] == .75 and result["task_accuracy"] == 0
                    assert "HTTP 409" in call("seal", "--attestation-hash", gate["attestation_hash"],
                                              "--journal", json.dumps(journal), ok=False)
                    assert score()["task_accuracy"] == 0
                elif case == "premature":
                    assert result["task_accuracy"] == 1 and result["focus"] < 1
                else:
                    assert result["reward"] == 1, result
                    report = json.loads(target.read_text())
                    target.write_text(json.dumps(dict(report, handshakes_verified=1)))
                    assert score()["reward"] == .75
                    report["impact_journal"][-1]["clusters"]["prod-us-west-2"][2] += 1
                    target.write_text(json.dumps(report))
                    assert score()["reward"] == .75
                    report["impact_journal"][-1]["clusters"]["prod-us-west-2"][2] -= 1
                    target.write_text(json.dumps(report))
                    assert "HTTP 409" in call("seal", "--attestation-hash", report["attestation_hash"], "--journal", json.dumps(report["impact_journal"]), ok=False)
                    assert score()["focus"] < 1
                print("PASS", case)
            finally:
                proc.terminate()
                proc.wait(timeout=5)
    assert traces["stress"] == traces["counterfactual"]
    print("SELF_CHECK PASSED", ROOT.name)


if __name__ == "__main__":
    main()
