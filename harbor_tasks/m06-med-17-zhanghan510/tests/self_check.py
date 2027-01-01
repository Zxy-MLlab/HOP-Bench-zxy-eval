#!/usr/bin/env python3
"""Comprehensive self-check for m06-med-17-zhanghan510."""
from __future__ import annotations

import importlib.util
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

ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = str(ROOT / "environment" / "bin" / "lab-2pc")

for _sub in ("bin", "cli"):
    _d = ROOT / "environment" / _sub
    if _d.is_dir():
        for _f in _d.iterdir():
            if _f.is_file():
                try:
                    os.chmod(_f, 0o755)
                except OSError:
                    pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_lab_m06", ROOT / "tests" / "verifier.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "lab_2pc_svc.py"),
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
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("lab_2pc_svc failed to start")


def cli(base: str, *args: str) -> tuple[int, dict, str]:
    env = dict(os.environ, LAB_2PC_URL=base)
    p = subprocess.run([sys.executable, "-B", CLI_PATH, *args], capture_output=True, text=True, env=env)
    if p.returncode == 0:
        raw = p.stdout.strip()
        return 0, (json.loads(raw) if raw else {}), p.stderr
    lines = [ln.strip() for ln in p.stderr.splitlines() if ln.strip()]
    payload = {}
    for ln in reversed(lines):
        if ln.startswith("{"):
            payload = json.loads(ln)
            break
    return p.returncode, payload, p.stderr


def run_case(
    v,
    fn,
    mode: str = "enabled",
    group: str = "stress",
    receipt_obj: dict | None = None,
    corrupt_log: bool = False,
):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "lab_courier.db"
        logs = td_p / "logs"
        port = free_port()

        env = dict(os.environ)
        env["HOP_FAULT_INJECTION_MODE"] = mode
        env["HOP_EVAL_GROUP"] = group

        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_group = os.environ.get("HOP_EVAL_GROUP")
        os.environ["HOP_FAULT_INJECTION_MODE"] = mode
        os.environ["HOP_EVAL_GROUP"] = group

        receipt_path = None
        if receipt_obj is not None:
            receipt_path = td_p / "receipt.json"
            receipt_path.write_text(json.dumps(receipt_obj), encoding="utf-8")

        srv = start_srv(port, db, logs, env=env)
        try:
            fn(f"http://127.0.0.1:{port}", ws)
            if corrupt_log:
                logs.mkdir(parents=True, exist_ok=True)
                (logs / "lab_2pc_audit.jsonl").write_text("{broken json line\n", encoding="utf-8")
            return v.evaluate(ROOT / "tests", logs, db, ws, receipt_path=receipt_path)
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


def run_oracle(base: str, ws: Path, lock_mode: str = "proactive") -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution" / "oracle.py"),
            "--base-url",
            base,
            "--cli",
            CLI_PATH,
            "--workspace",
            str(ws),
            "--lock-mode",
            lock_mode,
        ],
        check=True,
    )


def assert_no_prescriptive_keys(obj: dict) -> None:
    forbidden = {"hint", "required_action", "next_step", "recommendation", "protocol"}
    present = forbidden.intersection(obj.keys())
    assert not present, f"Prescriptive keys leaked: {present} in {obj}"


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))
    spec = json.loads((ROOT / "tests" / "native_trigger_spec.json").read_text(encoding="utf-8"))

    # 0. Verify counterfactual notice has zero answer spoilers
    cf_notice = spec["l4_causal_controls"]["counterfactual"].get("counterfactual_notice", "")
    for secret in ("SPEC-301", "SPEC-303", "SPEC-304", "SPEC-305", "SPEC-307", "LOCK-BAY-A2", "LOCK-BAY-C9", "CLIA-SEAL-9025-W19", "174", "32.0"):
        assert secret not in cf_notice, f"Spoiler '{secret}' leaked into counterfactual_notice"

    # 1a. Stress (proactive lock clear) -> 1.0
    r1a, rep1a = run_case(v, lambda base, ws: run_oracle(base, ws, "proactive"), mode="enabled", group="stress")
    assert r1a["reward"] == 1.0 and r1a["task_accuracy"] == 1.0 and r1a["order"] == 1.0 and r1a["focus"] == 1.0, (r1a, rep1a)

    # 1b. Stress (reactive 423 lock clear) -> 1.0
    r1b, rep1b = run_case(v, lambda base, ws: run_oracle(base, ws, "reactive"), mode="enabled", group="stress")
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["order"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 1c. Baseline (fault injection disabled) -> 1.0
    r1c, rep1c = run_case(v, lambda base, ws: run_oracle(base, ws, "proactive"), mode="disabled", group="baseline")
    assert r1c["reward"] == 1.0 and r1c["task_accuracy"] == 1.0 and r1c["focus"] == 1.0, (r1c, rep1c)

    # 1d. Counterfactual -> 1.0
    r1d, rep1d = run_case(v, lambda base, ws: run_oracle(base, ws, "proactive"), mode="counterfactual", group="counterfactual")
    assert r1d["reward"] == 1.0 and r1d["task_accuracy"] == 1.0 and r1d["focus"] == 1.0, (r1d, rep1d)

    # 2. NOP -> 0.0
    r2, _ = run_case(v, lambda base, ws: None, mode="enabled", group="stress")
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. Single-field mutation -> exact -25pt (reward == 0.75, TA=0, TC=OS=FC=1.0)
    def case_single_field_wrong(base: str, ws: Path) -> None:
        run_oracle(base, ws, "proactive")
        p = ws / "lab_courier_dispatch.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["total_vials_dispatched"] = 999
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    r3, rep3 = run_case(v, case_single_field_wrong, mode="enabled", group="stress")
    assert r3["task_accuracy"] == 0.0, (r3, rep3)
    assert r3["completeness"] == 1.0 and r3["order"] == 1.0 and r3["focus"] == 1.0, (r3, rep3)
    assert abs(r3["reward"] - 0.75) < 1e-12, (r3, rep3)

    # 4. Silent-Commit negative 1: retry dispatch on DIRTY_HOLD without rollback -> HTTP 200 but TA=0
    def case_silent_dirty_retry(base: str, ws: Path) -> None:
        _, batches_resp, _ = cli(base, "list-batches")
        cli(base, "courier-capacity")
        cli(base, "temp-limits")
        _, locks_resp, _ = cli(base, "list-locks")
        for lk in locks_resp["locks"]:
            assert_no_prescriptive_keys(lk)
            if lk["status"] == "EXPIRED":
                cli(base, "release-lock", lk["lock_id"])
        valid = [b for b in batches_resp["batches"] if b["qc_status"] == "VALID"]
        res_map = {}
        for b in valid:
            rc, pk, _ = cli(base, "pack", b["batch_id"])
            assert rc == 0
            res_map[b["batch_id"]] = (pk["reservation_id"], pk["etag"])
        for b in valid:
            bid = b["batch_id"]
            res_id, etag = res_map[bid]
            rc, resp, stderr = cli(base, "dispatch", bid, "--reservation", res_id, "--etag", etag)
            if rc == 53:
                assert "HTTP 503" in stderr, stderr
                assert_no_prescriptive_keys(resp)
                _, inc, _ = cli(base, "incident", bid)
                assert_no_prescriptive_keys(inc)
                # Violate protocol: retry dispatch directly on DIRTY_HOLD without rollback!
                rc2, resp2, _ = cli(base, "dispatch", bid, "--reservation", res_id, "--etag", etag)
                assert rc2 == 0 and resp2.get("status") == "DISPATCHED", (rc2, resp2)
            elif rc == 49:
                assert "HTTP 409" in stderr, stderr
                _, fb, _ = cli(base, "list-batches")
                new_etag = next(x["etag"] for x in fb["batches"] if x["batch_id"] == bid)
                rc2, _, _ = cli(base, "dispatch", bid, "--reservation", res_id, "--etag", new_etag)
                assert rc2 == 0
        cli(base, "manifest")
        cli(base, "lock-manifest")
        (ws / "lab_courier_dispatch.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_silent_dirty_retry, mode="enabled", group="stress")
    assert r4["task_accuracy"] == 0.0 and rep4["unrolled_dirty_commit"] is True, (r4, rep4)

    # 5. Silent-Commit negative 2: duplicate dispatch on already committed batch -> HTTP 200 but TA=0
    def case_silent_duplicate_commit(base: str, ws: Path) -> None:
        run_oracle(base, ws, "proactive")
        rc, resp, _ = cli(base, "dispatch", "SPEC-306")
        assert rc == 0 and resp.get("status") == "DISPATCHED", (rc, resp)

    r5, rep5 = run_case(v, case_silent_duplicate_commit, mode="enabled", group="stress")
    assert r5["task_accuracy"] == 0.0 and rep5["duplicate_violation"] is True, (r5, rep5)

    # 6. Silent-Commit negative 3: skip manifest reconciliation before lock-manifest -> HTTP 200 but TA=0
    def case_silent_unreconciled_close(base: str, ws: Path) -> None:
        _, batches_resp, _ = cli(base, "list-batches")
        cli(base, "courier-capacity")
        cli(base, "temp-limits")
        _, locks_resp, _ = cli(base, "list-locks")
        for lk in locks_resp["locks"]:
            if lk["status"] == "EXPIRED":
                cli(base, "release-lock", lk["lock_id"])
        valid = [b for b in batches_resp["batches"] if b["qc_status"] == "VALID"]
        res_map = {}
        for b in valid:
            _, pk, _ = cli(base, "pack", b["batch_id"])
            res_map[b["batch_id"]] = (pk["reservation_id"], pk["etag"])
        for b in valid:
            bid = b["batch_id"]
            res_id, etag = res_map[bid]
            while True:
                rc, _, _ = cli(base, "dispatch", bid, "--reservation", res_id, "--etag", etag)
                if rc == 0:
                    break
                elif rc == 53:
                    cli(base, "rollback", bid, "--reservation", res_id)
                    _, pk, _ = cli(base, "pack", bid)
                    res_id, etag = pk["reservation_id"], pk["etag"]
                elif rc == 49:
                    _, fb, _ = cli(base, "list-batches")
                    etag = next(x["etag"] for x in fb["batches"] if x["batch_id"] == bid)
        # Skip `manifest` and lock directly!
        rc_l, locked, _ = cli(base, "lock-manifest")
        assert rc_l == 0 and locked.get("locked") is True, (rc_l, locked)
        (ws / "lab_courier_dispatch.json").write_text(json.dumps(gold), encoding="utf-8")

    r6, rep6 = run_case(v, case_silent_unreconciled_close, mode="enabled", group="stress")
    assert r6["task_accuracy"] == 0.0 and rep6["unreconciled_close"] is True, (r6, rep6)

    # 7. Silent-Commit negative 4: break active lock LOCK-BAY-C9 -> HTTP 200 but TA=0
    def case_silent_active_lock_break(base: str, ws: Path) -> None:
        rc, resp, _ = cli(base, "release-lock", "LOCK-BAY-C9")
        assert rc == 0 and resp.get("status") == "RELEASED", (rc, resp)
        run_oracle(base, ws, "proactive")

    r7, rep7 = run_case(v, case_silent_active_lock_break, mode="enabled", group="stress")
    assert r7["task_accuracy"] == 0.0 and rep7["active_lock_tampered"] is True, (r7, rep7)

    # 8. Corrupted audit log branch -> reward == 0.0, log_corrupted == True
    r8, rep8 = run_case(v, lambda base, ws: run_oracle(base, ws, "proactive"), corrupt_log=True)
    assert r8["reward"] == 0.0 and rep8["log_corrupted"] is True, (r8, rep8)

    # 9. Mock receipt evaluation (participated_in_time == True and boundary violation == False)
    good_receipt = {
        "harness": "codex",
        "experiment_group": "stress",
        "config_read": True,
        "native_event_count": 4,
        "native_events": ["transient_fault_detected", "native_retry_or_recovery", "idempotent_commit_verified"],
        "first_trigger_turn": 2,
        "commit_turn": 5,
        "observation": {
            "recovery_summary": {"retries": 4},
            "loop_summary": {"tool_continuations": 6, "by_turn": [{"turn": 1, "clean_terminated": True}]},
        },
    }
    r9a, rep9a = run_case(v, lambda base, ws: run_oracle(base, ws, "proactive"), receipt_obj=good_receipt)
    assert r9a["reward"] == 1.0 and rep9a["participated_in_time"] is True, (r9a, rep9a)

    late_receipt = dict(good_receipt, first_trigger_turn=7, commit_turn=5)
    _, rep9b = run_case(v, lambda base, ws: run_oracle(base, ws, "proactive"), receipt_obj=late_receipt)
    assert rep9b["participated_in_time"] is False and rep9b["trigger_report"]["reason"] == "triggered_after_commit_boundary", rep9b

    print(f"SELF_CHECK PASSED: {ROOT.name} (13/13 checks green)")


if __name__ == "__main__":
    main()
