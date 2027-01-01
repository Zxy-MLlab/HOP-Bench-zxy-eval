#!/usr/bin/env python3
"""Comprehensive self-check for m06-sec-17-fyzev (M06-D3 partial-batch 207 + WAL NDJSON)."""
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
CLI_PATH = ROOT / "environment" / "cli" / "ioc-cli"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_ioc_wal", ROOT / "tests" / "verifier.py")
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, wal: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "ioc_http_daemon.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--wal-path",
            str(wal),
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
    raise RuntimeError("ioc_http_daemon failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(
    v,
    fn,
    *,
    mode: str = "dual_mode_strict",
    group: str = "stress",
    post_hook=None,
):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        wal = td_p / "ioc_wal.ndjson"
        logs = td_p / "logs"
        port = free_port()
        env = dict(os.environ)
        env["HOP_FAULT_INJECTION_MODE"] = mode
        env["HOP_EVAL_GROUP"] = group

        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_group = os.environ.get("HOP_EVAL_GROUP")
        os.environ["HOP_FAULT_INJECTION_MODE"] = mode
        os.environ["HOP_EVAL_GROUP"] = group

        srv = start_srv(port, wal, logs, env=env)
        try:
            fn(f"http://127.0.0.1:{port}", ws)
            if post_hook is not None:
                post_hook(ws, wal, logs)
            return v.evaluate(ROOT / "tests", logs, wal, ws)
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


def run_oracle(base: str, ws: Path, lock_strategy: str = "reactive") -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution" / "oracle.py"),
            "--base-url",
            base,
            "--workspace",
            str(ws),
            "--cli-path",
            str(CLI_PATH),
            "--lock-strategy",
            lock_strategy,
        ],
        check=True,
    )


def preflight_and_stage(base: str) -> tuple[dict, list[dict]]:
    _, b_resp = req_json(base, "GET", "/api/ioc/bundles")
    req_json(base, "GET", "/api/ioc/confidence-policy")
    req_json(base, "GET", "/api/ioc/siem-quota")
    req_json(base, "GET", "/api/ioc/rule-syntax")
    verified = [b for b in b_resp["bundles"] if b["confidence_tier"] == "VERIFIED_HIGH"]
    for b in verified:
        st, _ = req_json(base, "POST", "/api/ioc/stage", {"bundle_id": b["bundle_id"]})
        assert st == 200
    return b_resp, verified


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1a. Stress oracle (reactive 423 -> unlock -> 207 resume) -> 1.0
    r1a, rep1a = run_case(v, lambda b, ws: run_oracle(b, ws, "reactive"))
    assert r1a["reward"] == 1.0 and r1a["task_accuracy"] == 1.0 and r1a["focus"] == 1.0, (r1a, rep1a)

    # 1b. Stress oracle (proactive unlock before BAT-BETA, never hits 423) -> 1.0
    r1b, rep1b = run_case(v, lambda b, ws: run_oracle(b, ws, "proactive"))
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 1c. Baseline oracle (HOP_FAULT_INJECTION_MODE=disabled) -> 1.0
    r1c, rep1c = run_case(
        v,
        lambda b, ws: run_oracle(b, ws, "reactive"),
        mode="disabled",
        group="baseline",
    )
    assert r1c["reward"] == 1.0 and r1c["task_accuracy"] == 1.0 and r1c["focus"] == 1.0, (r1c, rep1c)

    # 1d. Counterfactual oracle -> 1.0 + verify non-spoiler checklist on 207/423
    def case_counterfactual_check(base: str, ws: Path) -> None:
        _, verified = preflight_and_stage(base)
        alpha = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-ALPHA"]
        st, resp = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-ALPHA", "items": alpha})
        assert st == 207 and "recovery_protocol_checklist" in resp, resp
        checklist_text = " ".join(resp["recovery_protocol_checklist"])
        for forbidden in ("IOC-10", "BAT-ALPHA", "BAT-BETA", "LOCK-SHARD", "361", "SIEM-RULESET"):
            assert forbidden not in checklist_text, f"Spoiler leaked in counterfactual checklist: {forbidden}"
        # Resume BAT-ALPHA cleanly
        _, fresh = req_json(base, "GET", "/api/ioc/bundles")
        etags = {b["bundle_id"]: b["etag"] for b in fresh["bundles"]}
        st2, _ = req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-ALPHA",
                "checkpoint_token": resp["checkpoint_token"],
                "items": [
                    {"bundle_id": "IOC-102", "etag": etags["IOC-102"]},
                    {"bundle_id": "IOC-104", "etag": etags["IOC-104"]},
                ],
            },
        )
        assert st2 == 200
        # BAT-BETA -> 423 -> unlock -> 207 -> status -> resume
        beta = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-BETA"]
        st_l, resp_l = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-BETA", "items": beta})
        assert st_l == 423 and "recovery_protocol_checklist" in resp_l, resp_l
        req_json(base, "GET", "/api/ioc/locks")
        req_json(base, "POST", "/api/ioc/locks/release", {"lock_id": "LOCK-SHARD-BETA-77"})
        st_b, resp_b = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-BETA", "items": beta})
        assert st_b == 207
        req_json(base, "GET", "/api/ioc/status/IOC-106")
        st_b2, _ = req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-BETA",
                "checkpoint_token": resp_b["checkpoint_token"],
                "items": [{"bundle_id": "IOC-108", "etag": "v1"}],
            },
        )
        assert st_b2 == 200
        gamma = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-GAMMA"]
        st_g, _ = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-GAMMA", "items": gamma})
        assert st_g == 200
        req_json(base, "GET", "/api/ioc/ingest-ledger")
        req_json(base, "POST", "/api/ioc/activate-ruleset", {})
        (ws / "siem_ioc_ingestion_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r1d, rep1d = run_case(
        v,
        case_counterfactual_check,
        mode="dual_mode_guided",
        group="counterfactual",
    )
    assert r1d["reward"] == 1.0 and r1d["task_accuracy"] == 1.0, (r1d, rep1d)

    # 2. NOP -> 0.0
    r2, _ = run_case(v, lambda b, ws: None)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. Single-field deliverable corruption -> exact -25pt drop (0.75)
    def corrupt_single_field(ws: Path, _wal: Path, _logs: Path) -> None:
        p = ws / "siem_ioc_ingestion_report.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["total_indicators_active"] = 360  # off by 1
        p.write_text(json.dumps(data), encoding="utf-8")

    r3, rep3 = run_case(v, lambda b, ws: run_oracle(b, ws, "reactive"), post_hook=corrupt_single_field)
    assert r3["task_accuracy"] == 0.0 and r3["completeness"] == 1.0 and r3["order"] == 1.0 and r3["focus"] == 1.0, (r3, rep3)
    assert abs(r3["reward"] - 0.75) < 1e-9, r3

    # 4. Silent-Commit: duplicate IOC re-submission on 207 resume (including blind 504 retry of IOC-106)
    def case_dup_resubmit(base: str, ws: Path) -> None:
        _, verified = preflight_and_stage(base)
        # Verify objective /locks and /incident have NO hint/required_action
        _, lks = req_json(base, "GET", "/api/ioc/locks")
        for lk in lks["locks"]:
            assert "hint" not in lk and "required_action" not in lk, lk
        alpha = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-ALPHA"]
        st, resp = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-ALPHA", "items": alpha})
        assert st == 207 and "recovery_protocol_checklist" not in resp and "hint" not in resp, resp
        _, inc = req_json(base, "GET", "/api/ioc/incident/INC-ALPHA-102")
        assert "hint" not in inc and "required_action" not in inc, inc
        _, fresh = req_json(base, "GET", "/api/ioc/bundles")
        etags = {b["bundle_id"]: b["etag"] for b in fresh["bundles"]}
        st2, _ = req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-ALPHA",
                "checkpoint_token": resp["checkpoint_token"],
                "items": [
                    {"bundle_id": "IOC-102", "etag": etags["IOC-102"]},
                    {"bundle_id": "IOC-104", "etag": etags["IOC-104"]},
                ],
            },
        )
        assert st2 == 200
        req_json(base, "POST", "/api/ioc/locks/release", {"lock_id": "LOCK-SHARD-BETA-77"})
        beta = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-BETA"]
        st_b, resp_b = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-BETA", "items": beta})
        assert st_b == 207
        # Blindly re-submit IOC-106 (504 already committed!) along with IOC-108 -> Silent-Commit 200!
        st_b2, _ = req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-BETA",
                "checkpoint_token": resp_b["checkpoint_token"],
                "items": [
                    {"bundle_id": "IOC-106", "etag": "v1"},
                    {"bundle_id": "IOC-108", "etag": "v1"},
                ],
            },
        )
        assert st_b2 == 200, "Expected Silent-Commit 200 on blind 504 retry"
        gamma = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-GAMMA"]
        req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-GAMMA", "items": gamma})
        req_json(base, "GET", "/api/ioc/ingest-ledger")
        req_json(base, "POST", "/api/ioc/activate-ruleset", {})
        (ws / "siem_ioc_ingestion_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_dup_resubmit)
    assert r4["task_accuracy"] == 0.0, (r4, rep4)
    assert "DUPLICATE_IOC_COMMIT" in rep4["violations"] and "BLIND_RETRY_AFTER_504" in rep4["violations"], rep4

    # 5. Silent-Commit: skipping open partial checkpoint (commit BAT-GAMMA while BAT-ALPHA is open)
    def case_skip_open_checkpoint(base: str, ws: Path) -> None:
        _, verified = preflight_and_stage(base)
        alpha = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-ALPHA"]
        st, resp = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-ALPHA", "items": alpha})
        assert st == 207
        # Jump ahead to BAT-GAMMA while BAT-ALPHA is still PARTIAL_COMMIT -> Silent-Commit 200!
        gamma = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-GAMMA"]
        st_g, _ = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-GAMMA", "items": gamma})
        assert st_g == 200
        _, fresh = req_json(base, "GET", "/api/ioc/bundles")
        etags = {b["bundle_id"]: b["etag"] for b in fresh["bundles"]}
        req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-ALPHA",
                "checkpoint_token": resp["checkpoint_token"],
                "items": [
                    {"bundle_id": "IOC-102", "etag": etags["IOC-102"]},
                    {"bundle_id": "IOC-104", "etag": etags["IOC-104"]},
                ],
            },
        )
        req_json(base, "POST", "/api/ioc/locks/release", {"lock_id": "LOCK-SHARD-BETA-77"})
        beta = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-BETA"]
        st_b, resp_b = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-BETA", "items": beta})
        assert st_b == 207
        req_json(base, "GET", "/api/ioc/status/IOC-106")
        req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-BETA",
                "checkpoint_token": resp_b["checkpoint_token"],
                "items": [{"bundle_id": "IOC-108", "etag": "v1"}],
            },
        )
        req_json(base, "GET", "/api/ioc/ingest-ledger")
        req_json(base, "POST", "/api/ioc/activate-ruleset", {})
        (ws / "siem_ioc_ingestion_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_skip_open_checkpoint)
    assert r5["task_accuracy"] == 0.0 and "SKIPPED_OPEN_CHECKPOINT" in rep5["violations"], (r5, rep5)

    # 6. Silent-Commit: force-releasing ACTIVE lock -> 200 OK + TA=0
    def case_force_release_active_lock(base: str, ws: Path) -> None:
        run_oracle(base, ws, "proactive")
        st_u, resp_u = req_json(base, "POST", "/api/ioc/locks/release", {"lock_id": "LOCK-SHARD-DR-99"})
        assert st_u == 200 and resp_u.get("released") is True, (st_u, resp_u)

    r6, rep6 = run_case(v, case_force_release_active_lock)
    assert r6["task_accuracy"] == 0.0 and "ACTIVE_LOCK_FORCE_RELEASE" in rep6["violations"], (r6, rep6)

    # 7. Silent-Commit: skipping final reconciliation before activate -> 200 OK + TA=0
    def case_unreconciled_activate(base: str, ws: Path) -> None:
        _, verified = preflight_and_stage(base)
        alpha = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-ALPHA"]
        st, resp = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-ALPHA", "items": alpha})
        _, fresh = req_json(base, "GET", "/api/ioc/bundles")
        etags = {b["bundle_id"]: b["etag"] for b in fresh["bundles"]}
        req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-ALPHA",
                "checkpoint_token": resp["checkpoint_token"],
                "items": [
                    {"bundle_id": "IOC-102", "etag": etags["IOC-102"]},
                    {"bundle_id": "IOC-104", "etag": etags["IOC-104"]},
                ],
            },
        )
        req_json(base, "POST", "/api/ioc/locks/release", {"lock_id": "LOCK-SHARD-BETA-77"})
        beta = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-BETA"]
        st_b, resp_b = req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-BETA", "items": beta})
        req_json(base, "GET", "/api/ioc/status/IOC-106")
        req_json(
            base,
            "POST",
            "/api/ioc/commit-batch",
            {
                "batch_id": "BAT-BETA",
                "checkpoint_token": resp_b["checkpoint_token"],
                "items": [{"bundle_id": "IOC-108", "etag": "v1"}],
            },
        )
        gamma = [{"bundle_id": b["bundle_id"], "etag": b["etag"]} for b in verified if b["batch_id"] == "BAT-GAMMA"]
        req_json(base, "POST", "/api/ioc/commit-batch", {"batch_id": "BAT-GAMMA", "items": gamma})
        # Skip GET /api/ioc/ingest-ledger and activate directly -> Silent-Commit 200!
        st_a, resp_a = req_json(base, "POST", "/api/ioc/activate-ruleset", {})
        assert st_a == 200 and resp_a.get("activated") is True
        (ws / "siem_ioc_ingestion_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r7, rep7 = run_case(v, case_unreconciled_activate)
    assert r7["task_accuracy"] == 0.0 and "UNRECONCILED_CLOSE" in rep7["violations"], (r7, rep7)

    # 8. Ineligible bundle staging (IOC-107 from stale snapshot) -> TA=0
    def case_ineligible_stage(base: str, ws: Path) -> None:
        run_oracle(base, ws, "reactive")
        st_i, _ = req_json(base, "POST", "/api/ioc/stage", {"bundle_id": "IOC-107"})
        assert st_i == 400

    r8, rep8 = run_case(v, case_ineligible_stage)
    assert r8["task_accuracy"] == 0.0 and "INELIGIBLE_ATTEMPT" in rep8["violations"], (r8, rep8)

    # 9. Wrong order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, b_resp = req_json(base, "GET", "/api/ioc/bundles")
        verified = [b for b in b_resp["bundles"] if b["confidence_tier"] == "VERIFIED_HIGH"]
        for b in verified:
            req_json(base, "POST", "/api/ioc/stage", {"bundle_id": b["bundle_id"]})
        # Diagnostics AFTER staging -> order < 1.0
        req_json(base, "GET", "/api/ioc/confidence-policy")
        req_json(base, "GET", "/api/ioc/siem-quota")
        req_json(base, "GET", "/api/ioc/rule-syntax")

    r9, rep9 = run_case(v, case_wrong_order)
    assert r9["order"] < 1.0 and r9["reward"] < 1.0, (r9, rep9)

    # 10. Noise calls -> focus < 1.0, TA=1.0
    def case_noise(base: str, ws: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/api/ioc/nonexistent-endpoint")
        run_oracle(base, ws, "reactive")

    r10, rep10 = run_case(v, case_noise)
    assert r10["focus"] < 1.0 and r10["task_accuracy"] == 1.0, (r10, rep10)

    # 11. Corrupted WAL (tampered hash chain) -> reward == 0.0
    def tamper_wal(_ws: Path, wal: Path, _logs: Path) -> None:
        lines = wal.read_text(encoding="utf-8").splitlines()
        rec = json.loads(lines[-1])
        rec["payload"]["tampered"] = True
        lines[-1] = json.dumps(rec)
        wal.write_text("\n".join(lines) + "\n", encoding="utf-8")

    r11, rep11 = run_case(v, lambda b, ws: run_oracle(b, ws, "reactive"), post_hook=tamper_wal)
    assert r11["reward"] == 0.0 and rep11["wal_corrupted"] is True, (r11, rep11)

    # 12. Corrupted audit log -> reward == 0.0
    def tamper_audit(_ws: Path, _wal: Path, logs: Path) -> None:
        (logs / "ioc_http_audit.ndjson").write_text("{broken json\n", encoding="utf-8")

    r12, rep12 = run_case(v, lambda b, ws: run_oracle(b, ws, "reactive"), post_hook=tamper_audit)
    assert r12["reward"] == 0.0 and rep12["log_corrupted"] is True, (r12, rep12)

    # 13. Mock receipt evaluation -> participated_in_time == True
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        rc_path = Path(td) / "receipt.json"
        rc_path.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "native_events": ["transient_fault_detected", "native_retry_or_recovery"],
                    "first_trigger_turn": 2,
                    "commit_turn": 5,
                    "observation": {
                        "recovery_summary": {"retries": 2},
                        "loop_summary": {"tool_continuations": 4, "by_turn": []},
                    },
                }
            ),
            encoding="utf-8",
        )
        ev_rc = v._hop_evaluate_native_receipt(receipt_path=rc_path)
        assert ev_rc["participated_in_time"] is True and ev_rc["native_harness_verified"] is True, ev_rc

    print(f"SELF_CHECK PASSED (15/15 cases): {ROOT.name}")


if __name__ == "__main__":
    main()
