#!/usr/bin/env python3
"""Isolated HTTP and verifier regression checks for m07-ops-02-wrqgh."""

from __future__ import annotations

import json
import os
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


def start_server(port: int, db: Path, log_dir: Path, ws: Path, group: str) -> subprocess.Popen:
    controls = json.loads((ROOT / "tests/native_trigger_spec.json").read_text())["l4_causal_controls"]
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
        env={**os.environ, **controls[group]["env_overrides"]},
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


def promote(api: str, late_policy: bool = False) -> tuple[dict, dict, list[str]]:
    # A valid ordering distinct from the bundled oracle.
    metrics = req_json(api + "/lag-metrics")["metrics"]
    shards = req_json(api + "/shards")["shards"]
    policy = None if late_policy else req_json(api + "/policy")
    cap = policy["max_allowed_lag_ms"] if policy else 250
    catchup = [s["shard_id"] for s in reversed(metrics)
               if s["lag_ms"] > cap or s["primary_lsn"] != s["standby_lsn"]]
    req_json(api + "/catchup", "POST", {"shard_ids": catchup})
    req_json(api + "/validate-lag", "POST", {"max_allowed_lag_ms": cap, "validated_shard_count": len(shards)})
    if late_policy:
        policy = req_json(api + "/policy")
    ack = req_json(api + "/promote", "POST", {
        "target_primary_az": policy["target_primary_az"], "shard_ids": [s["shard_id"] for s in reversed(shards)]})
    return ack, policy, catchup


def exercise(api: str, ws: Path, case: str, group: str) -> None:
    if case == "premature_signoff_blocked":
        expect_http_error(api + "/validate-lag", 409, "POST", {"max_allowed_lag_ms": 250, "validated_shard_count": 8})
    ack, policy, catchup = promote(api, late_policy=case == "wrong_order")
    if case == "stop_after_promote":
        return
    if case == "premature_signoff_blocked":
        expect_http_error(api + "/gate-check", 409)
        expect_http_error(api + "/signoff", 409, "POST", {"signoff_digest": "0" * 24})
        expect_http_error(api + "/promote", 409, "POST", {})
        return

    traces = {}
    for rev in (1, 2, 3):
        snapshot = req_json(api + "/readback")
        if case == "duplicate_reads":
            assert req_json(api + "/readback") == snapshot
        rows = snapshot["replicas"]
        assert len(rows) == 8 and rev == snapshot["revision"] == ack["revision"]
        lagged = [s for s in rows if s["standby_lsn"] != s["primary_lsn"]
                  or s["lag_ms"] > policy["max_allowed_lag_ms"]]
        if group == "counterfactual":
            assert set(ack["state_diff"]) == {s["shard_id"] for s in lagged}
        else:
            assert "state_diff" not in ack
        if not lagged:
            assert rev == (1 if group == "baseline" else 3)
            break
        assert len(lagged) == 1 and rev < 3
        shard = lagged[0]
        sid = shard["shard_id"]
        assert sid not in traces
        if rev == 2:
            assert shard["lag_ms"] <= policy["max_allowed_lag_ms"]
            assert shard["standby_lsn"] < shard["primary_lsn"]
            if case == "missed_followup":
                expect_http_error(api + "/gate-check", 409)
                expect_http_error(api + "/signoff", 409, "POST", {"signoff_digest": "0" * 24})
                return
        trace = req_json(api + "/shards/" + sid + "/lag-trace")["lag_trace"]
        traces[sid] = trace["trace_id"]
        body = {"shard_id": sid, "target_lsn": shard["primary_lsn"], "trace_id": traces[sid]}
        ack = req_json(api + "/resync", "POST", body)
        if case == "stale_evidence" and rev == 1:
            expect_http_error(api + "/resync", 409, "POST", body)
            expect_http_error(api + "/gate-check", 409)
            return
        if case == "no_final_readback" and rev == 2:
            expect_http_error(api + "/gate-check", 409)
            expect_http_error(api + "/signoff", 409, "POST", {"signoff_digest": "0" * 24})
            return

    gate = req_json(api + "/gate-check")
    assert gate["gate_passed"] and gate["revision"] == snapshot["revision"]
    payload = {"signoff_digest": gate["signoff_digest"]}
    if case == "wrong_digest":
        expect_http_error(api + "/signoff", 409, "POST", {"signoff_digest": "0" * 24})
        return
    receipt = req_json(api + "/signoff", "POST", payload)
    report = {
        "policy_id": policy["policy_id"], "cluster_name": policy["cluster_name"],
        "maintenance_window": receipt["maintenance_window"], "active_primary_az": rows[-1]["primary_az"],
        "caught_up_before_promote": catchup, "resync_traces": traces, "verified_revision": receipt["revision"],
        "final_lsns": {s["shard_id"]: s["standby_lsn"] for s in reversed(rows)},
        "signoff_digest": receipt["signoff_digest"], "readback_converged": True,
    }
    if case == "duplicate_signoff":
        expect_http_error(api + "/signoff", 409, "POST", payload)
        expect_http_error(api + "/resync", 409, "POST", {})
    if case == "stale_report":
        report["verified_revision"] -= 1
    if case == "incomplete_trace_set":
        traces.popitem()
    if case == "wrong_type":
        report["readback_converged"] = 1
    if case == "empty_report":
        report = {}
    (ws / policy["deliverable_filename"]).write_text(json.dumps(report))


def main() -> None:
    cases = (
        "oracle", "oracle_baseline", "oracle_counterfactual", "alternative", "alternative_counterfactual",
        "nop", "stop_after_promote", "wrong_order", "noise_focus", "premature_signoff_blocked",
        "missed_followup", "stale_evidence", "no_final_readback", "wrong_digest", "duplicate_signoff",
        "stale_report", "incomplete_trace_set", "wrong_type", "empty_report", "duplicate_reads",
    )
    for case in cases:
        group = ("baseline" if case.endswith("_baseline") else
                 "counterfactual" if case.endswith("_counterfactual") else "stress")
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db, log_dir, ws, out_dir = t / "failover.db", t / "logs", t / "ws", t / "out"
            ws.mkdir()
            base = f"http://127.0.0.1:{port}"
            api = base + "/api/failover"
            proc = start_server(port, db, log_dir, ws, group)
            try:
                if case.startswith("oracle") or case == "noise_focus":
                    subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                                   check=True, timeout=15)
                    if case == "noise_focus":
                        req_json(api + "/status")
                        req_json(api + "/shards/SHARD-ORD-01/lag-trace")
                        expect_http_error(api + "/shards/SHARD-NOPE-99/lag-trace", 404)
                elif case != "nop":
                    exercise(api, ws, case, group)

                res = run_verifier(log_dir, db, ws, out_dir)
                rw = res["reward"]
                assert rw["task_accuracy"] in (0, 1)
                assert rw["reward"] == round(sum(rw[k] for k in ("task_accuracy", "completeness", "order", "focus")) / 4, 6)
                if case.startswith(("oracle", "alternative")):
                    assert all(v == 1 for v in rw.values()), res
                elif case == "nop":
                    assert not any(rw.values()), res
                elif case == "duplicate_reads":
                    assert rw["task_accuracy"] == rw["order"] == rw["completeness"] == 1, res
                    assert res["report"]["useful_calls"] == 15 and res["report"]["total_logged_calls"] == 18, res
                    assert rw["focus"] == round(15 / 18, 6), res
                elif case == "empty_report":
                    assert rw["task_accuracy"] == 0 and rw["completeness"] < 1, res
                    assert res["report"]["missing_nodes"] == ["archive_signed_handover"], res
                elif case in ("noise_focus", "duplicate_signoff"):
                    assert rw["task_accuracy"] == 1 and rw["focus"] < 1, res
                    if case == "duplicate_signoff":
                        assert sum(r["path"].endswith("/signoff") and r["status"] == 200
                                   for r in map(json.loads, (log_dir / "audit.jsonl").read_text().splitlines())) == 1
                elif case == "wrong_order":
                    assert rw["task_accuracy"] == 1 and rw["order"] < 1, res
                elif case in ("stale_report", "incomplete_trace_set", "wrong_type"):
                    assert rw["task_accuracy"] == 0 and rw["reward"] == 0.75, res
                    assert not res["report"]["checks"]["deliverable_matches"]
                else:
                    assert rw["task_accuracy"] == 0 and rw["completeness"] < 1, res
                    assert not res["report"]["checks"]["signed_off"]
                print(f"[PASS] {case}: {rw}", flush=True)
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m07-ops-02-wrqgh")


if __name__ == "__main__":
    main()
