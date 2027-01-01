#!/usr/bin/env python3
"""Comprehensive self-check for m06-sec-15-dhtaaa123 (DNSSEC ZSK/DS 2PC Rollover INC-9028)."""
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
CLI_PATH = ROOT / "environment" / "cli" / "dnssec_ctl.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_dns_m06", ROOT / "tests" / "verifier.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "dns_2pc_svc.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db-path",
            str(db),
            "--log-dir",
            str(log_dir),
        ],
        env=env,
    )
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError("dns_2pc_svc failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn, mode: str = "stress"):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "dns_rollover.db"
        logs = td_p / "logs"
        port = free_port()
        env = dict(os.environ)
        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_group = os.environ.get("HOP_EVAL_GROUP")

        if mode == "baseline":
            env["HOP_FAULT_INJECTION_MODE"] = "disabled"
            env["HOP_EVAL_GROUP"] = "baseline"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "disabled"
            os.environ["HOP_EVAL_GROUP"] = "baseline"
        elif mode == "counterfactual":
            env["HOP_FAULT_INJECTION_MODE"] = "counterfactual"
            env["HOP_EVAL_GROUP"] = "counterfactual"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "counterfactual"
            os.environ["HOP_EVAL_GROUP"] = "counterfactual"
        else:
            env["HOP_FAULT_INJECTION_MODE"] = "strict_silent_commit"
            env["HOP_EVAL_GROUP"] = "stress"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "strict_silent_commit"
            os.environ["HOP_EVAL_GROUP"] = "stress"

        srv = start_srv(port, db, logs, env=env)
        try:
            fn(f"http://127.0.0.1:{port}", ws, logs)
            return v.evaluate(ROOT / "tests", logs, db, ws)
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


def run_oracle(base: str, ws: Path, proactive: bool = False) -> None:
    cmd = [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)]
    if proactive:
        cmd.append("--proactive-lock")
    subprocess.run(cmd, check=True)


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1a. Stress oracle (reactive lock clearing via 423) -> 1.0
    r1, rep1 = run_case(v, lambda base, ws, _logs: run_oracle(base, ws, proactive=False), mode="stress")
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 1b. Stress oracle (proactive lock clearing without hitting 423) -> 1.0
    r1p, rep1p = run_case(v, lambda base, ws, _logs: run_oracle(base, ws, proactive=True), mode="stress")
    assert r1p["reward"] == 1.0 and r1p["task_accuracy"] == 1.0 and r1p["focus"] == 1.0, (r1p, rep1p)

    # 1c. Baseline oracle (zero faults) -> 1.0
    r1b, rep1b = run_case(v, lambda base, ws, _logs: run_oracle(base, ws, proactive=False), mode="baseline")
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 1d. Counterfactual oracle -> 1.0
    r1c, rep1c = run_case(v, lambda base, ws, _logs: run_oracle(base, ws, proactive=False), mode="counterfactual")
    assert r1c["reward"] == 1.0 and r1c["task_accuracy"] == 1.0 and r1c["focus"] == 1.0, (r1c, rep1c)

    # 2. NOP -> 0.0
    r2, _ = run_case(v, lambda _base, _ws, _logs: None, mode="stress")
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. Single-field mutation on deliverable -> exact -25pt (0.75)
    def case_single_field_mutation(base: str, ws: Path, _logs: Path) -> None:
        run_oracle(base, ws, proactive=False)
        p = ws / "dnssec_rollover_summary.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["total_ds_records_published"] = int(obj["total_ds_records_published"]) + 1
        p.write_text(json.dumps(obj, indent=2), encoding="utf-8")

    r3, rep3 = run_case(v, case_single_field_mutation, mode="stress")
    assert r3["task_accuracy"] == 0.0 and r3["completeness"] == 1.0 and r3["order"] == 1.0 and r3["focus"] == 1.0, (r3, rep3)
    assert r3["reward"] == 0.75, (r3, rep3)

    # 4. Silent-Commit #1: Dirty 503 bypass (retrying publish-ds without rollback-zsk -> silent 200, TA=0)
    def case_silent_dirty_bypass(base: str, ws: Path, _logs: Path) -> None:
        _, zresp = req_json(base, "GET", "/api/dns/zones")
        req_json(base, "GET", "/api/dns/parent-delegation")
        req_json(base, "GET", "/api/dns/ttl-window")
        req_json(base, "GET", "/api/dns/ksk-inventory")
        req_json(base, "GET", "/api/dns/locks")
        req_json(base, "POST", "/api/dns/release-lock", {"lock_id": "LOCK-EPP-9028-Z04"})
        for z in [x for x in zresp["zones"] if x["rollover_status"] == "ELIGIBLE"]:
            req_json(base, "POST", "/api/dns/stage-zsk", {"zone_id": z["zone_id"]})
        # ZONE-01 hits 503 dirty; blindly retry without rollback -> Silent 200!
        st1, _ = req_json(base, "POST", "/api/dns/publish-ds", {"zone_id": "ZONE-01", "etag": "v1"})
        assert st1 == 503
        st2, resp2 = req_json(base, "POST", "/api/dns/publish-ds", {"zone_id": "ZONE-01", "etag": "v1"})
        assert st2 == 200 and resp2.get("status") == "PUBLISHED"
        req_json(base, "GET", "/api/dns/ds-ledger")
        req_json(base, "POST", "/api/dns/seal-rollover", {})
        (ws / "dnssec_rollover_summary.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_silent_dirty_bypass, mode="stress")
    assert r4["task_accuracy"] == 0.0 and rep4["dirty_reservation_bypass"] is True, (r4, rep4)

    # 5. Silent-Commit #2: Duplicate DS publication after 504 -> silent 200, TA=0
    def case_silent_dup_504(base: str, ws: Path, _logs: Path) -> None:
        _, zresp = req_json(base, "GET", "/api/dns/zones")
        req_json(base, "GET", "/api/dns/parent-delegation")
        req_json(base, "GET", "/api/dns/ttl-window")
        req_json(base, "GET", "/api/dns/ksk-inventory")
        req_json(base, "POST", "/api/dns/stage-zsk", {"zone_id": "ZONE-06"})
        st1, _ = req_json(base, "POST", "/api/dns/publish-ds", {"zone_id": "ZONE-06", "etag": "v1"})
        assert st1 == 504
        st2, resp2 = req_json(base, "POST", "/api/dns/publish-ds", {"zone_id": "ZONE-06", "etag": "v1"})
        assert st2 == 200 and resp2.get("status") == "PUBLISHED"
        (ws / "dnssec_rollover_summary.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_silent_dup_504, mode="stress")
    assert r5["task_accuracy"] == 0.0 and rep5["duplicate_ds_publication"] is True, (r5, rep5)

    # 6. Silent-Commit #3: Force-releasing ACTIVE_LEASE decoy lock -> silent 200, TA=0
    def case_silent_active_lock(base: str, ws: Path, _logs: Path) -> None:
        st_l, locks = req_json(base, "GET", "/api/dns/locks")
        assert st_l == 200
        for lk in locks["locks"]:
            for forbidden in ("hint", "required_action", "next_step", "safe_to_release"):
                assert forbidden not in lk, lk
        st_brk, resp_brk = req_json(base, "POST", "/api/dns/release-lock", {"lock_id": "LOCK-EPP-9011-ACT"})
        assert st_brk == 200 and resp_brk.get("released") is True
        run_oracle(base, ws, proactive=False)

    r6, rep6 = run_case(v, case_silent_active_lock, mode="stress")
    assert r6["task_accuracy"] == 0.0 and rep6["active_lock_force_released"] is True, (r6, rep6)

    # 7. Silent-Commit #4: Unreconciled seal (skipping final ds-ledger) -> silent 200, TA=0
    def case_silent_unreconciled_seal(base: str, ws: Path, _logs: Path) -> None:
        req_json(base, "GET", "/api/dns/zones")
        req_json(base, "GET", "/api/dns/parent-delegation")
        req_json(base, "GET", "/api/dns/ttl-window")
        req_json(base, "GET", "/api/dns/ksk-inventory")
        req_json(base, "POST", "/api/dns/stage-zsk", {"zone_id": "ZONE-08"})
        st_p, _ = req_json(base, "POST", "/api/dns/publish-ds", {"zone_id": "ZONE-08", "etag": "v1"})
        assert st_p == 200
        st_s, resp_s = req_json(base, "POST", "/api/dns/seal-rollover", {})
        assert st_s == 200 and resp_s.get("sealed") is True
        (ws / "dnssec_rollover_summary.json").write_text(json.dumps(gold), encoding="utf-8")

    r7, rep7 = run_case(v, case_silent_unreconciled_seal, mode="stress")
    assert r7["task_accuracy"] == 0.0 and rep7["unreconciled_seal"] is True, (r7, rep7)

    # 8. Objective telemetry & CLI non-zero stderr contract
    def case_cli_and_telemetry(base: str, _ws: Path, _logs: Path) -> None:
        req_json(base, "POST", "/api/dns/stage-zsk", {"zone_id": "ZONE-01"})
        proc = subprocess.run(
            [sys.executable, "-B", str(CLI_PATH), "--base-url", base, "publish-ds", "--zone", "ZONE-01", "--etag", "v1"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0 and proc.stderr.startswith("HTTP 503\n"), (proc.returncode, proc.stderr)
        err_obj = json.loads("\n".join(proc.stderr.splitlines()[1:]))
        assert err_obj.get("committed") is False
        st_i, inc = req_json(base, "GET", "/api/dns/incident/ZONE-01")
        assert st_i == 200 and inc["reservation_state"] == "DIRTY_RRSIG_BUFFER"
        for forbidden in ("hint", "required_action", "next_step", "recommended_command"):
            assert forbidden not in inc, inc

    run_case(v, case_cli_and_telemetry, mode="stress")

    # 9. Corrupted audit log branch -> reward=0.0, log_corrupted=True
    def case_corrupted_log(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws, proactive=False)
        with (logs / "dns_2pc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted_json_line\n")

    r9, rep9 = run_case(v, case_corrupted_log, mode="stress")
    assert r9["reward"] == 0.0 and rep9["log_corrupted"] is True, (r9, rep9)

    # 10. Mock receipt evaluation (valid + out-of-order + corrupted)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        rc_ok = Path(td) / "receipt_ok.json"
        rc_ok.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "first_trigger_turn": 2,
                    "commit_turn": 5,
                    "observation": {
                        "recovery_summary": {"faults_observed": 5, "retries": 4},
                        "events": ["transient_fault_detected", "native_retry_or_recovery"],
                    },
                }
            ),
            encoding="utf-8",
        )
        ev_ok = v._hop_evaluate_native_receipt(rc_ok)
        assert ev_ok["participated_in_time"] is True and ev_ok["trigger_count"] >= 4, ev_ok

        rc_late = Path(td) / "receipt_late.json"
        rc_late.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 1,
                    "first_trigger_turn": 6,
                    "commit_turn": 5,
                    "observation": {"recovery_summary": {"faults_observed": 1, "retries": 1}},
                }
            ),
            encoding="utf-8",
        )
        ev_late = v._hop_evaluate_native_receipt(rc_late)
        assert ev_late["participated_in_time"] is False and ev_late["reason"] == "triggered_after_commit_boundary", ev_late

    print(f"SELF_CHECK PASSED (all 13 checks): {ROOT.name}")


if __name__ == "__main__":
    main()
