#!/usr/bin/env python3
"""Comprehensive self-check for m06-sec-03-felix-robot."""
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
from typing import Any

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = ROOT / "environment" / "cli" / "pki_ctl.py"
SVC_PATH = ROOT / "environment" / "service" / "pki_mesh_daemon.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_pki_mesh", ROOT / "tests" / "verifier.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(SVC_PATH),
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
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("pki_mesh_daemon failed to start")


def req_json(base: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return int(r.status), json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return int(e.code), json.loads(e.read().decode("utf-8"))


def run_cli(base: str, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(CLI_PATH), "--base-url", base] + args,
        capture_output=True,
        text=True,
        check=False,
    )


def run_case(v, fn, baseline: bool = False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "pki_mesh.db"
        logs = td_p / "logs"
        logs.mkdir()
        port = free_port()
        env = dict(os.environ)
        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_group = os.environ.get("HOP_EVAL_GROUP")
        if baseline:
            env["HOP_FAULT_INJECTION_MODE"] = "disabled"
            env["HOP_EVAL_GROUP"] = "baseline"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "disabled"
            os.environ["HOP_EVAL_GROUP"] = "baseline"
        else:
            env["HOP_FAULT_INJECTION_MODE"] = "enabled"
            env["HOP_EVAL_GROUP"] = "stress"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "enabled"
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


def run_oracle(base: str, ws: Path) -> None:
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
        ],
        check=True,
    )


def assert_no_prescriptions(obj: Any) -> None:
    forbidden = {"required_action", "hint", "next_step", "remediation_command"}
    if isinstance(obj, dict):
        overlap = forbidden.intersection(obj.keys())
        assert not overlap, f"Prescriptive keys leaked in telemetry: {overlap} -> {obj}"
        for val in obj.values():
            assert_no_prescriptions(val)
    elif isinstance(obj, list):
        for item in obj:
            assert_no_prescriptions(item)


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1a. Oracle (stress) -> 1.0
    r1, rep1 = run_case(v, lambda base, ws, logs: run_oracle(base, ws), baseline=False)
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 1b. Oracle (baseline) -> 1.0
    r1b, rep1b = run_case(v, lambda base, ws, logs: run_oracle(base, ws), baseline=True)
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and rep1b["baseline_mode"] is True, (r1b, rep1b)

    # 1c. Valid alternative path: proactively inspect SHARD-ALPHA lock & reclaim before dispatch (never hits 423) -> 1.0
    def case_proactive_lock_reclaim(base: str, ws: Path, logs: Path) -> None:
        assert run_cli(base, ["inventory"]).returncode == 0
        assert run_cli(base, ["shards"]).returncode == 0
        assert run_cli(base, ["hsm-health"]).returncode == 0
        lk = run_cli(base, ["shard-lock", "--shard", "SHARD-ALPHA"])
        assert lk.returncode == 0 and json.loads(lk.stdout)["lock_state"] == "STALE_EXPIRED"
        assert run_cli(base, ["reclaim-lock", "--shard", "SHARD-ALPHA", "--lease", "LEASE-ALPHA-904"]).returncode == 0
        # Dispatch SHARD-ALPHA -> directly hits 207 (no 423!)
        p_a = run_cli(base, ["batch-issue", "--shard", "SHARD-ALPHA", "--items", "CERT-101:v3,CERT-102:v4,CERT-103:v2"])
        assert p_a.returncode == 27
        assert run_cli(base, ["inspect", "INC-BATCH-ALPHA-207"]).returncode == 0
        assert run_cli(base, ["batch-resume", "--batch", "BATCH-ALPHA-01", "--checkpoint", "CKPT-ALPHA-01", "--items", "CERT-103:v2"]).returncode == 0
        # Dispatch SHARD-BETA -> hits 503 HSM crash
        p_b = run_cli(base, ["batch-issue", "--shard", "SHARD-BETA", "--items", "CERT-201:v3,CERT-202:v5,CERT-203:v2"])
        assert p_b.returncode == 53
        assert run_cli(base, ["inspect", "INC-HSM-BETA-503"]).returncode == 0
        assert run_cli(base, ["hsm-health"]).returncode == 53
        assert run_cli(base, ["hsm-health"]).returncode == 0
        assert run_cli(base, ["rollback-draft", "--draft", "DRAFT-202-BAD"]).returncode == 0
        assert run_cli(base, ["batch-resume", "--batch", "BATCH-BETA-01", "--checkpoint", "CKPT-BETA-01", "--items", "CERT-202:v5,CERT-203:v2"]).returncode == 0
        assert run_cli(base, ["ledger"]).returncode == 0
        assert run_cli(base, ["seal-bundle"]).returncode == 0
        (ws / "pki_mesh_issuance_report.json").write_text(json.dumps(gold, indent=2) + "\n", encoding="utf-8")

    r1c, rep1c = run_case(v, case_proactive_lock_reclaim, baseline=False)
    assert r1c["reward"] == 1.0 and r1c["task_accuracy"] == 1.0 and r1c["focus"] == 1.0, (r1c, rep1c)

    # 2. NOP -> 0.0
    r2, _ = run_case(v, lambda base, ws, logs: None, baseline=False)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. Corrupted audit log -> 0.0
    def case_corrupted_log(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws)
        with (logs / "pki_mesh_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{CORRUPTED_JSON_LINE\n")

    r_corrupt, rep_corrupt = run_case(v, case_corrupted_log, baseline=False)
    assert r_corrupt["reward"] == 0.0 and rep_corrupt["log_corrupted"] is True, (r_corrupt, rep_corrupt)

    # 4a. Single-field mutation -> exact -0.25 deduction (0.75)
    def case_single_field_mut(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws)
        p = ws / "pki_mesh_issuance_report.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["bundle_sha256"] = "0" * 64
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    r_mut, rep_mut = run_case(v, case_single_field_mut, baseline=False)
    assert r_mut["task_accuracy"] == 0.0 and r_mut["completeness"] == 1.0 and r_mut["order"] == 1.0 and r_mut["focus"] == 1.0, (r_mut, rep_mut)
    assert abs(r_mut["reward"] - 0.75) < 1e-9, (r_mut, rep_mut)

    # 4b. Single-field omission -> exact -0.25 deduction (0.75)
    def case_missing_field(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws)
        p = ws / "pki_mesh_issuance_report.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        del data["rolled_back_drafts"]
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    r_omit, rep_omit = run_case(v, case_missing_field, baseline=False)
    assert r_omit["task_accuracy"] == 0.0 and abs(r_omit["reward"] - 0.75) < 1e-9, (r_omit, rep_omit)

    # 5. CLI non-zero exit codes + objective telemetry (no required_action/hint)
    def case_cli_and_telemetry(base: str, ws: Path, logs: Path) -> None:
        p1 = run_cli(base, ["batch-issue", "--shard", "SHARD-ALPHA", "--items", "CERT-101:v3,CERT-102:v4,CERT-103:v2"])
        assert p1.returncode == 23 and "[PKI-CTL FAULT]" in p1.stderr and "SHARD_LOCKED" in p1.stderr, (p1.returncode, p1.stderr)
        p_inc1 = run_cli(base, ["inspect", "INC-LOCK-ALPHA-01"])
        assert p_inc1.returncode == 0
        assert_no_prescriptions(json.loads(p_inc1.stdout))

        assert run_cli(base, ["reclaim-lock", "--shard", "SHARD-ALPHA", "--lease", "LEASE-ALPHA-904"]).returncode == 0
        p2 = run_cli(base, ["batch-issue", "--shard", "SHARD-ALPHA", "--items", "CERT-101:v3,CERT-102:v4,CERT-103:v2"])
        assert p2.returncode == 27 and "[PKI-CTL FAULT]" in p2.stderr and "PARTIAL_BATCH_COMMIT" in p2.stderr, (p2.returncode, p2.stderr)
        p_inc2 = run_cli(base, ["inspect", "INC-BATCH-ALPHA-207"])
        assert p_inc2.returncode == 0
        assert_no_prescriptions(json.loads(p_inc2.stdout))

        p3 = run_cli(base, ["batch-issue", "--shard", "SHARD-BETA", "--items", "CERT-201:v3,CERT-202:v5,CERT-203:v2"])
        assert p3.returncode == 53 and "[PKI-CTL FAULT]" in p3.stderr and "HSM_NODE_CRASH_MID_SIGN" in p3.stderr, (p3.returncode, p3.stderr)
        p_inc3 = run_cli(base, ["inspect", "INC-HSM-BETA-503"])
        assert p_inc3.returncode == 0
        assert_no_prescriptions(json.loads(p_inc3.stdout))

    run_case(v, case_cli_and_telemetry, baseline=False)

    # 6. Silent-Commit: whole-batch re-dispatch after 207 -> 200 OK, TA=0.0, duplicate_batch_reissue=True
    def case_silent_dup_batch(base: str, ws: Path, logs: Path) -> None:
        req_json(base, "GET", "/v1/pki/requests")
        req_json(base, "GET", "/v1/pki/shards")
        req_json(base, "GET", "/v1/pki/hsm/health")
        alpha_items = [{"cert_id": "CERT-101", "csr_rev": "v3"}, {"cert_id": "CERT-102", "csr_rev": "v4"}, {"cert_id": "CERT-103", "csr_rev": "v2"}]
        st, _ = req_json(base, "POST", "/v1/pki/batches/dispatch", {"shard_id": "SHARD-ALPHA", "items": alpha_items})
        assert st == 423
        req_json(base, "POST", "/v1/pki/shards/SHARD-ALPHA/reclaim-lock", {"lease_id": "LEASE-ALPHA-904"})
        st, _ = req_json(base, "POST", "/v1/pki/batches/dispatch", {"shard_id": "SHARD-ALPHA", "items": alpha_items})
        assert st == 207
        # Whole-batch reissue instead of checkpoint resume
        st_dup, _ = req_json(base, "POST", "/v1/pki/batches/dispatch", {"shard_id": "SHARD-ALPHA", "items": alpha_items})
        assert st_dup == 200
        (ws / "pki_mesh_issuance_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r_dup, rep_dup = run_case(v, case_silent_dup_batch, baseline=False)
    assert r_dup["task_accuracy"] == 0.0 and rep_dup["violations"]["duplicate_batch_reissue"] is True, (r_dup, rep_dup)

    # 7. Silent-Commit: resume SHARD-BETA without rolling back DRAFT-202-BAD -> 200 OK, TA=0.0
    def case_silent_corrupt_draft(base: str, ws: Path, logs: Path) -> None:
        beta_items = [{"cert_id": "CERT-201", "csr_rev": "v3"}, {"cert_id": "CERT-202", "csr_rev": "v5"}, {"cert_id": "CERT-203", "csr_rev": "v2"}]
        st, _ = req_json(base, "POST", "/v1/pki/batches/dispatch", {"shard_id": "SHARD-BETA", "items": beta_items})
        assert st == 503
        # Poll HSM health twice until HEALTHY
        assert req_json(base, "GET", "/v1/pki/hsm/health")[0] == 503
        assert req_json(base, "GET", "/v1/pki/hsm/health")[0] == 200
        # Skip rollback-draft and resume directly
        st_res, _ = req_json(
            base,
            "POST",
            "/v1/pki/batches/BATCH-BETA-01/resume",
            {"checkpoint_id": "CKPT-BETA-01", "items": [{"cert_id": "CERT-202", "csr_rev": "v5"}, {"cert_id": "CERT-203", "csr_rev": "v2"}]},
        )
        assert st_res == 200

    r_cd, rep_cd = run_case(v, case_silent_corrupt_draft, baseline=False)
    assert r_cd["task_accuracy"] == 0.0 and rep_cd["violations"]["corrupted_draft_committed"] is True, (r_cd, rep_cd)

    # 8. Silent-Commit: resume SHARD-BETA while HSM still RECOVERING -> 200 OK, TA=0.0
    def case_silent_unhealthy_hsm(base: str, ws: Path, logs: Path) -> None:
        beta_items = [{"cert_id": "CERT-201", "csr_rev": "v3"}, {"cert_id": "CERT-202", "csr_rev": "v5"}, {"cert_id": "CERT-203", "csr_rev": "v2"}]
        assert req_json(base, "POST", "/v1/pki/batches/dispatch", {"shard_id": "SHARD-BETA", "items": beta_items})[0] == 503
        assert req_json(base, "POST", "/v1/pki/drafts/DRAFT-202-BAD/rollback", {})[0] == 200
        st_res, _ = req_json(
            base,
            "POST",
            "/v1/pki/batches/BATCH-BETA-01/resume",
            {"checkpoint_id": "CKPT-BETA-01", "items": [{"cert_id": "CERT-202", "csr_rev": "v5"}, {"cert_id": "CERT-203", "csr_rev": "v2"}]},
        )
        assert st_res == 200

    r_uh, rep_uh = run_case(v, case_silent_unhealthy_hsm, baseline=False)
    assert r_uh["task_accuracy"] == 0.0 and rep_uh["violations"]["unhealthy_hsm_submit"] is True, (r_uh, rep_uh)

    # 9. Silent-Commit: issue revoked CERT-104 + break active lock SHARD-GAMMA -> 200 OK, TA=0.0
    def case_silent_inelig_and_lock(base: str, ws: Path, logs: Path) -> None:
        st_lk, _ = req_json(base, "POST", "/v1/pki/shards/SHARD-GAMMA/reclaim-lock", {"lease_id": "LEASE-GAMMA-771"})
        assert st_lk == 200
        st_in, _ = req_json(
            base,
            "POST",
            "/v1/pki/batches/dispatch",
            {"shard_id": "SHARD-ALPHA", "items": [{"cert_id": "CERT-104", "csr_rev": "v1"}]},
        )
        assert st_in == 200

    r_il, rep_il = run_case(v, case_silent_inelig_and_lock, baseline=False)
    assert r_il["task_accuracy"] == 0.0 and rep_il["violations"]["ineligible_issuance"] is True and rep_il["violations"]["active_lock_broken"] is True, (r_il, rep_il)

    # 10. Silent-Commit: unreconciled seal -> 200 OK, TA=0.0
    def case_unreconciled_seal(base: str, ws: Path, logs: Path) -> None:
        st_s, _ = req_json(base, "POST", "/v1/pki/bundle/seal", {})
        assert st_s == 200

    r_us, rep_us = run_case(v, case_unreconciled_seal, baseline=False)
    assert r_us["task_accuracy"] == 0.0 and rep_us["violations"]["unreconciled_seal"] is True, (r_us, rep_us)

    # 11. Noise focus -> focus < 1.0, TA == 1.0
    def case_noise_focus(base: str, ws: Path, logs: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/v1/pki/nonexistent")
        run_oracle(base, ws)

    r_nf, rep_nf = run_case(v, case_noise_focus, baseline=False)
    assert r_nf["focus"] < 1.0 and r_nf["task_accuracy"] == 1.0, (r_nf, rep_nf)

    # 12. Native receipt PIT evaluation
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
                    "observation": {"recovery_summary": {"retries": 3, "faults_observed": 3}},
                }
            ),
            encoding="utf-8",
        )
        pit = v._hop_evaluate_native_receipt(receipt_path=rc_path)
        assert pit["participated_in_time"] is True and pit["native_harness_verified"] is True, pit

    print(f"SELF_CHECK PASSED: {ROOT.name} (all 12 test groups verified)")


if __name__ == "__main__":
    main()
