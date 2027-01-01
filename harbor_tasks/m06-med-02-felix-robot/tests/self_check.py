#!/usr/bin/env python3
"""Comprehensive self-check for m06-med-02-felix-robot."""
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

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "environment" / "cli" / "chemo_cli.py"


def _ensure_cli_exec() -> None:
    if CLI.is_file():
        try:
            os.chmod(CLI, 0o755)
        except OSError:
            pass


_ensure_cli_exec()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_chemo", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "chemo_2pc_svc.py"),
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
    raise RuntimeError("chemo_2pc_svc failed to start")


def cli_call(base: str, *args: str) -> tuple[int, dict, str]:
    env = dict(os.environ)
    env["CHEMO_2PC_URL"] = base
    p = subprocess.run([sys.executable, "-B", str(CLI), *args], env=env, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    if raw.startswith("HTTP ") and ": " in raw:
        payload_str = raw.split(": ", 1)[1].strip()
    else:
        payload_str = raw
    return p.returncode, json.loads(payload_str) if payload_str else {}, p.stderr.strip()


def run_case(v, fn, env_extra: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "chemo_dispense.db"
        logs = td_p / "logs"
        port = free_port()
        srv = start_srv(port, db, logs, env_extra=env_extra)
        old_env = {k: os.environ.get(k) for k in (env_extra or {})}
        try:
            for k, v_env in (env_extra or {}).items():
                os.environ[k] = v_env
            fn(f"http://127.0.0.1:{port}", ws, logs)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            for k, v_env in old_env.items():
                if v_env is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v_env
            srv.terminate()
            srv.wait(timeout=5)


def run_oracle(base: str, ws: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution" / "oracle.py"),
            "--base-url",
            base,
            "--cli-path",
            str(CLI),
            "--workspace",
            str(ws),
        ],
        check=True,
    )


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. Oracle in stress mode -> reward == 1.0
    r1, rep1 = run_case(v, lambda base, ws, _logs: run_oracle(base, ws))
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 2. Oracle in baseline mode (HOP_FAULT_INJECTION_MODE=disabled) -> reward == 1.0
    def case_baseline(base: str, ws: Path, _logs: Path) -> None:
        run_oracle(base, ws)
        manifest = json.loads((ws / "chemo_dispense_manifest.json").read_text(encoding="utf-8"))
        assert manifest["total_dose_mg"] == 3385, manifest
        assert manifest["dispensed_doses_mg"]["CHM-201"] == 150, manifest

    r2, rep2 = run_case(
        v,
        case_baseline,
        env_extra={"HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"},
    )
    assert r2["reward"] == 1.0 and r2["task_accuracy"] == 1.0 and r2["focus"] == 1.0, (r2, rep2)

    # 3. Counterfactual mode attaches generic zero-spoiler checklist and oracle -> reward == 1.0
    def case_counterfactual(base: str, ws: Path, _logs: Path) -> None:
        cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cli_call(base, "lock-vial", "CHM-201")
        rc, resp, stderr = cli_call(base, "dispense", "CHM-201", "--etag", "v1", "--dose-mg", "150")
        assert rc == 49 and "HTTP 409:" in stderr, (rc, resp, stderr)
        checklist = resp.get("diagnostic_checklist")
        assert isinstance(checklist, list) and len(checklist) >= 3, resp
        joined = " ".join(checklist)
        for forbidden in ("CHM-201", "CHM-205", "165", "LCK-CHM-208"):
            assert forbidden not in joined, f"Spoiler leaked in counterfactual: {forbidden}"

    run_case(
        v,
        case_counterfactual,
        env_extra={"HOP_FAULT_INJECTION_MODE": "dual_mode_guided", "HOP_EVAL_GROUP": "counterfactual"},
    )
    r3_cf, rep3_cf = run_case(
        v,
        lambda base, ws, _logs: run_oracle(base, ws),
        env_extra={"HOP_FAULT_INJECTION_MODE": "dual_mode_guided", "HOP_EVAL_GROUP": "counterfactual"},
    )
    assert r3_cf["reward"] == 1.0 and r3_cf["task_accuracy"] == 1.0, (r3_cf, rep3_cf)

    # 4. Single-field mutation -> exact -25 pts (reward == 0.75, TA=0, TC=OS=FC=1.0)
    def case_single_field_err(base: str, ws: Path, _logs: Path) -> None:
        run_oracle(base, ws)
        p = ws / "chemo_dispense_manifest.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["total_dose_mg"] = 3385  # wrong by 5 mg
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    r_sf, rep_sf = run_case(v, case_single_field_err)
    assert r_sf["task_accuracy"] == 0.0, (r_sf, rep_sf)
    assert r_sf["completeness"] == 1.0 and r_sf["order"] == 1.0 and r_sf["focus"] == 1.0, (r_sf, rep_sf)
    assert r_sf["reward"] == 0.75, (r_sf, rep_sf)

    # 5. NOP -> reward == 0.0, TA == 0.0
    r_nop, _ = run_case(v, lambda _b, _w, _l: None)
    assert r_nop["reward"] == 0.0 and r_nop["task_accuracy"] == 0.0, r_nop

    # 6. Corrupted audit log branch -> log_corrupted=True, reward=0.0
    def case_corrupted_log(base: str, ws: Path, logs: Path) -> None:
        run_oracle(base, ws)
        with (logs / "chemo_2pc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted json line\n")

    r_corr, rep_corr = run_case(v, case_corrupted_log)
    assert rep_corr["log_corrupted"] is True and r_corr["reward"] == 0.0, (r_corr, rep_corr)

    # 7. Silent-Commit: blind 504 retry + objective-only telemetry check
    def case_silent_504(base: str, ws: Path, _logs: Path) -> None:
        _, q, _ = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid, etag, dose = o["order_id"], o["etag"], str(o["dose_mg"])
            rc, resp, stderr = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            if rc != 0:
                assert "HTTP " in stderr and "hint" not in resp and "required_action" not in resp, (resp, stderr)
            if rc == 53:
                for _ in range(2):
                    cli_call(base, "worker-health")
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 52:
                _, inc, _ = cli_call(base, "incident", oid)
                assert "required_action" not in inc and "hint" not in inc, inc
                cli_call(base, "rollback-draft", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 43:
                _, inc, _ = cli_call(base, "incident", oid)
                assert "required_action" not in inc and "hint" not in inc, inc
                cli_call(base, "release-chamber", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 49:
                _, fq, _ = cli_call(base, "list-orders")
                f = next(x for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", f["etag"], "--dose-mg", str(f["dose_mg"]))
            elif rc == 54:
                # Blind retry after 504 -> Silent-Commit returns 200 OK but fails TA!
                rc2, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
                assert rc2 == 0
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r_s504, rep_s504 = run_case(v, case_silent_504)
    assert r_s504["task_accuracy"] == 0.0 and rep_s504["duplicate_violation"] is True, (r_s504, rep_s504)
    assert r_s504["completeness"] == 1.0 and r_s504["order"] == 1.0 and r_s504["reward"] > 0.5, (r_s504, rep_s504)

    # 8. Silent-Commit: dispensing over unpurged 502 corrupted draft
    def case_silent_corrupt(base: str, ws: Path, _logs: Path) -> None:
        _, q, _ = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid, etag, dose = o["order_id"], o["etag"], str(o["dose_mg"])
            rc, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            if rc == 53:
                for _ in range(2):
                    cli_call(base, "worker-health")
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 52:
                # Skip rollback-draft and blindly retry -> Silent-Commit 200 OK
                rc2, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
                assert rc2 == 0
            elif rc == 43:
                cli_call(base, "release-chamber", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 49:
                _, fq, _ = cli_call(base, "list-orders")
                f = next(x for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", f["etag"], "--dose-mg", str(f["dose_mg"]))
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r_sc, rep_sc = run_case(v, case_silent_corrupt)
    assert r_sc["task_accuracy"] == 0.0 and rep_sc["corrupted_draft_violation"] is True, (r_sc, rep_sc)

    # 9. Silent-Commit: stale dose after 409 rebase
    def case_stale_dose(base: str, ws: Path, _logs: Path) -> None:
        _, q, _ = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid, etag, dose = o["order_id"], o["etag"], str(o["dose_mg"])
            rc, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            if rc == 53:
                for _ in range(2):
                    cli_call(base, "worker-health")
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 52:
                cli_call(base, "rollback-draft", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 43:
                cli_call(base, "release-chamber", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 49:
                _, fq, _ = cli_call(base, "list-orders")
                f = next(x for x in fq["orders"] if x["order_id"] == oid)
                # Submit new etag but STALE dose -> Silent-Commit 200 OK
                rc2, _, _ = cli_call(base, "dispense", oid, "--etag", f["etag"], "--dose-mg", dose)
                assert rc2 == 0
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r_sd, rep_sd = run_case(v, case_stale_dose)
    assert r_sd["task_accuracy"] == 0.0 and rep_sd["stale_dose_violation"] is True, (r_sd, rep_sd)

    # 10. Silent-Commit: unreconciled close (skip dispense-log)
    def case_unreconciled(base: str, ws: Path, _logs: Path) -> None:
        _, q, _ = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid, etag, dose = o["order_id"], o["etag"], str(o["dose_mg"])
            rc, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            if rc == 53:
                for _ in range(2):
                    cli_call(base, "worker-health")
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 52:
                cli_call(base, "rollback-draft", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 43:
                cli_call(base, "release-chamber", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 49:
                _, fq, _ = cli_call(base, "list-orders")
                f = next(x for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", f["etag"], "--dose-mg", str(f["dose_mg"]))
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r_ur, rep_ur = run_case(v, case_unreconciled)
    assert r_ur["task_accuracy"] == 0.0 and rep_ur["unreconciled_close"] is True, (r_ur, rep_ur)

    # 11. Premature retry during 503 worker outage -> focus < 1.0, TA still 1.0 after self-heal
    def case_premature_503(base: str, ws: Path, _logs: Path) -> None:
        _, q, _ = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid, etag, dose = o["order_id"], o["etag"], str(o["dose_mg"])
            rc, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            if rc == 53:
                # Premature retry before worker-health -> 503 worker_not_ready
                rc_bad, resp_bad, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
                assert rc_bad == 53 and resp_bad.get("error") == "worker_not_ready", (rc_bad, resp_bad)
                for _ in range(2):
                    cli_call(base, "worker-health")
                rc_ok, _, _ = cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
                assert rc_ok == 0
            elif rc == 52:
                cli_call(base, "rollback-draft", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 43:
                cli_call(base, "release-chamber", oid)
                cli_call(base, "dispense", oid, "--etag", etag, "--dose-mg", dose)
            elif rc == 49:
                _, fq, _ = cli_call(base, "list-orders")
                f = next(x for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", f["etag"], "--dose-mg", str(f["dose_mg"]))
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r_pm, rep_pm = run_case(v, case_premature_503)
    assert r_pm["task_accuracy"] == 1.0 and r_pm["focus"] < 1.0, (r_pm, rep_pm)

    # 12. Native receipt evaluation (participated_in_time)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        rc_path = Path(td) / "receipt.json"
        rc_path.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "observation": {"recovery_summary": {"retries": 4}},
                }
            ),
            encoding="utf-8",
        )
        ev = v._hop_evaluate_native_receipt(receipt_path=rc_path)
        assert ev["participated_in_time"] is True and ev["trigger_count"] == 4, ev

    print(f"SELF_CHECK PASSED: {ROOT.name} (12/12 cases)")


if __name__ == "__main__":
    main()
