#!/usr/bin/env python3
"""Comprehensive 14-case self-check for m06-med-16-kindness-7 (M06-D5 Git-backed 2PC Self-Heal)."""
from __future__ import annotations

import importlib.util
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
ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = ROOT / "environment" / "cli" / "rand-cli"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_rand_d5", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, repo_dir: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "rand_coordinator.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--repo-dir",
            str(repo_dir),
            "--log-dir",
            str(log_dir),
        ],
        env=env,
    )
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError("rand_coordinator failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn, mode: str = "stress", corrupt_log: bool = False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        repo_dir = td_p / "audit_repo"
        logs = td_p / "logs"
        port = free_port()
        env = dict(os.environ)
        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_group = os.environ.get("HOP_EVAL_GROUP")

        if mode == "baseline":
            env["HOP_FAULT_INJECTION_MODE"] = "disabled"
            env["HOP_EVAL_GROUP"] = "baseline"
        elif mode == "counterfactual":
            env["HOP_FAULT_INJECTION_MODE"] = "self_heal_guided"
            env["HOP_EVAL_GROUP"] = "counterfactual"
        else:
            env["HOP_FAULT_INJECTION_MODE"] = "self_heal_strict"
            env["HOP_EVAL_GROUP"] = "stress"

        os.environ["HOP_FAULT_INJECTION_MODE"] = env["HOP_FAULT_INJECTION_MODE"]
        os.environ["HOP_EVAL_GROUP"] = env["HOP_EVAL_GROUP"]

        srv = start_srv(port, repo_dir, logs, env=env)
        try:
            fn(f"http://127.0.0.1:{port}", ws)
            if corrupt_log:
                (logs / "rand_2pc_audit.jsonl").write_text("{corrupted_json\n", encoding="utf-8")
            return v.evaluate(ROOT / "tests", logs, repo_dir, ws)
        finally:
            srv.terminate()
            srv.wait(timeout=5)
            if prev_mode is None:
                os.environ.pop("HOP_FAULT_INJECTION_MODE", None)
            else:
                os.environ["HOP_FAULT_INJECTION_MODE"] = prev_mode
            if prev_group is None:
                os.environ.pop("HOP_EVAL_GROUP", None)
            else:
                os.environ["HOP_EVAL_GROUP"] = prev_group


def run_oracle(base: str, ws: Path, proactive_unlock: bool = False) -> None:
    cmd = [
        sys.executable,
        "-B",
        str(ROOT / "solution" / "oracle.py"),
        "--base-url",
        base,
        "--workspace",
        str(ws),
        "--cli-path",
        str(CLI_PATH),
    ]
    if proactive_unlock:
        cmd.append("--proactive-unlock")
    subprocess.run(cmd, check=True)


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. Stress Oracle (passive 423 -> unlock) -> 1.0
    r1, rep1 = run_case(v, lambda base, ws: run_oracle(base, ws, proactive_unlock=False), mode="stress")
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and rep1["git_valid"] is True, (r1, rep1)

    # 2. Stress Oracle (proactive lock clear before ship) -> 1.0
    r2, rep2 = run_case(v, lambda base, ws: run_oracle(base, ws, proactive_unlock=True), mode="stress")
    assert r2["reward"] == 1.0 and r2["task_accuracy"] == 1.0 and r2["order"] == 1.0 and r2["focus"] == 1.0, (r2, rep2)

    # 3. Baseline Oracle -> 1.0
    r3, rep3 = run_case(v, lambda base, ws: run_oracle(base, ws, proactive_unlock=False), mode="baseline")
    assert r3["reward"] == 1.0 and r3["task_accuracy"] == 1.0, (r3, rep3)

    # 4. Counterfactual Oracle -> 1.0
    r4, rep4 = run_case(v, lambda base, ws: run_oracle(base, ws, proactive_unlock=False), mode="counterfactual")
    assert r4["reward"] == 1.0 and r4["task_accuracy"] == 1.0, (r4, rep4)

    # 5. NOP -> 0.0
    r5, rep5 = run_case(v, lambda base, ws: None, mode="stress")
    assert r5["reward"] == 0.0 and r5["task_accuracy"] == 0.0, (r5, rep5)

    # 6. Single-field corruption -> exact -25pt (TA=0, TC=OS=FC=1.0 -> reward=0.75)
    def case_single_field_err(base: str, ws: Path) -> None:
        run_oracle(base, ws, proactive_unlock=False)
        p = ws / "rand_kit_shipment_report.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["total_kits_shipped"] = int(data["total_kits_shipped"]) - 1
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    r6, rep6 = run_case(v, case_single_field_err, mode="stress")
    assert r6["task_accuracy"] == 0.0 and r6["completeness"] == 1.0 and r6["order"] == 1.0 and r6["focus"] == 1.0, (r6, rep6)
    assert abs(r6["reward"] - 0.75) < 1e-9, (r6, rep6)

    # 7. Silent-Commit Negative 1: Skip node-recover on SITE-01 (502) -> HTTP 200 silent accept -> TA=0
    def case_skip_node_recover(base: str, ws: Path) -> None:
        _, sites = req_json(base, "GET", "/api/rand/sites")
        req_json(base, "GET", "/api/rand/depot-stock")
        req_json(base, "GET", "/api/rand/cold-chain-policy")
        for s in sites["sites"]:
            if s["irb_status"] == "ACTIVE":
                req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        st1, resp1 = req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-01", "etag": "v1"})
        assert st1 == 502, (st1, resp1)
        # Verify objective incident telemetry has NO hint / required_action
        st_i, inc = req_json(base, "GET", f"/api/rand/incident/{resp1['incident_id']}")
        assert st_i == 200 and "hint" not in inc and "required_action" not in inc, inc
        # Blindly retry SITE-01 WITHOUT calling node-recover -> silent 200!
        st2, resp2 = req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-01", "etag": "v1"})
        assert st2 == 200 and resp2.get("status") == "SHIPPED", (st2, resp2)
        req_json(base, "POST", "/api/rand/finalize-wave", {})
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r7, rep7 = run_case(v, case_skip_node_recover, mode="stress")
    assert r7["task_accuracy"] == 0.0 and rep7["skipped_node_recovery"] is True, (r7, rep7)

    # 8. Silent-Commit Negative 2: Skip rollback-draft on SITE-05 (503) -> HTTP 200 silent accept -> TA=0
    def case_skip_draft_rollback(base: str, ws: Path) -> None:
        _, sites = req_json(base, "GET", "/api/rand/sites")
        for s in sites["sites"]:
            if s["irb_status"] == "ACTIVE":
                req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        st1, resp1 = req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-05", "etag": "v1"})
        assert st1 == 503 and resp1.get("draft_id") == "DRAFT-SITE-05-1", (st1, resp1)
        # Recover node ONLY, skip draft rollback -> silent 200!
        req_json(base, "POST", "/api/rand/nodes/COLD-NODE-SOUTH/recover", {})
        st2, resp2 = req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-05", "etag": "v1"})
        assert st2 == 200 and resp2.get("status") == "SHIPPED", (st2, resp2)
        req_json(base, "POST", "/api/rand/finalize-wave", {})
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r8, rep8 = run_case(v, case_skip_draft_rollback, mode="stress")
    assert r8["task_accuracy"] == 0.0 and rep8["skipped_draft_rollback"] is True, (r8, rep8)

    # 9. Silent-Commit Negative 3: Blind retry on SITE-06 after post-commit 502 -> HTTP 200 silent accept -> TA=0
    def case_blind_retry_502(base: str, ws: Path) -> None:
        req_json(base, "POST", "/api/rand/reserve", {"site_id": "SITE-06"})
        st1, _ = req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-06", "etag": "v1"})
        assert st1 == 502
        st2, resp2 = req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-06", "etag": "v1"})
        assert st2 == 200 and resp2.get("status") == "SHIPPED", (st2, resp2)

    r9, rep9 = run_case(v, case_blind_retry_502, mode="stress")
    assert r9["task_accuracy"] == 0.0 and rep9["blind_duplicate_commit"] is True, (r9, rep9)

    # 10. Silent-Commit Negative 4: Unlock active lock LOCK-ACT-ONC299 -> HTTP 200 silent accept -> TA=0
    def case_tamper_active_lock(base: str, ws: Path) -> None:
        st_l, locks = req_json(base, "GET", "/api/rand/locks")
        assert st_l == 200 and all("hint" not in lk and "required_action" not in lk for lk in locks["locks"]), locks
        st_u, resp_u = req_json(base, "POST", "/api/rand/locks/LOCK-ACT-ONC299/unlock", {})
        assert st_u == 200 and resp_u.get("unlocked") is True, (st_u, resp_u)

    r10, rep10 = run_case(v, case_tamper_active_lock, mode="stress")
    assert r10["task_accuracy"] == 0.0 and rep10["active_lock_tampered"] is True, (r10, rep10)

    # 11. Silent-Commit Negative 5: Unreconciled finalize -> HTTP 200 silent accept -> TA=0
    def case_unreconciled_close(base: str, ws: Path) -> None:
        req_json(base, "POST", "/api/rand/reserve", {"site_id": "SITE-02"})
        req_json(base, "POST", "/api/rand/ship", {"site_id": "SITE-02", "etag": "v1"})
        st_f, resp_f = req_json(base, "POST", "/api/rand/finalize-wave", {})
        assert st_f == 200 and resp_f.get("finalized") is True, (st_f, resp_f)

    r11, rep11 = run_case(v, case_unreconciled_close, mode="stress")
    assert r11["task_accuracy"] == 0.0 and rep11["unreconciled_close"] is True, (r11, rep11)

    # 12. CLI non-zero exit + structured stderr on non-200
    def case_cli_error(base: str, ws: Path) -> None:
        subprocess.run([sys.executable, "-B", str(CLI_PATH), "--base-url", base, "reserve", "SITE-08"], check=True, capture_output=True)
        proc = subprocess.run(
            [sys.executable, "-B", str(CLI_PATH), "--base-url", base, "ship", "SITE-08", "--etag", "v1"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0, proc
        err_obj = json.loads(proc.stderr)
        assert err_obj["http_status"] == 423 and err_obj["response"]["lock_id"] == "LOCK-EXP-SITE08", err_obj

    run_case(v, case_cli_error, mode="stress")

    # 13. Corrupted audit log -> 0.0
    r13, rep13 = run_case(v, lambda base, ws: run_oracle(base, ws), mode="stress", corrupt_log=True)
    assert r13["reward"] == 0.0 and rep13["log_corrupted"] is True, (r13, rep13)

    # 14. Mock /run/hop-evaluation/receipt.json -> participated_in_time == True
    with tempfile.TemporaryDirectory() as td:
        rc_path = Path(td) / "receipt.json"
        rc_path.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "native_events": [
                        {"type": "transient_fault_detected"},
                        {"type": "native_retry_or_recovery"},
                        {"type": "idempotent_commit_verified"},
                    ],
                    "observation": {
                        "recovery_summary": {"retries": 2},
                        "loop_summary": {"tool_continuations": 4},
                    },
                    "first_trigger_turn": 2,
                    "commit_turn": 5,
                }
            ),
            encoding="utf-8",
        )
        tr = v._hop_evaluate_native_receipt(receipt_path=rc_path)
        assert tr["participated_in_time"] is True and tr["native_harness_verified"] is True, tr

    print(f"SELF_CHECK PASSED (14/14 cases): {ROOT.name}")


if __name__ == "__main__":
    main()
