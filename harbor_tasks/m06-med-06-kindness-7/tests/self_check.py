#!/usr/bin/env python3
"""Comprehensive self-check for m06-med-06-kindness-7 (M06-D3 + Silent-Commit + WAL-NDJSON)."""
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
CLI = ROOT / "environment" / "bin" / "kit-2pc"
DAEMON = ROOT / "environment" / "service" / "cssd_http_daemon.py"


def _chmod_bins() -> None:
    for sub in ("bin", "cli"):
        d = ROOT / "environment" / sub
        if d.is_dir():
            for f in d.iterdir():
                if f.is_file():
                    try:
                        os.chmod(f, 0o755)
                    except OSError:
                        pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_cssd", ROOT / "tests" / "verifier.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def start_daemon(port: int, wal: Path, log_dir: Path, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env.pop("HOP_FAULT_INJECTION_MODE", None)
    env.pop("HOP_EVAL_GROUP", None)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(DAEMON),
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
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("cssd_http_daemon failed to start")


def cli_raw(base: str, *args: str) -> tuple[int, str, str, dict]:
    env = dict(os.environ)
    env["KIT_2PC_URL"] = base
    p = subprocess.run([sys.executable, "-B", str(CLI), *args], env=env, capture_output=True, text=True)
    if p.returncode == 0:
        data = json.loads(p.stdout.strip()) if p.stdout.strip() else {}
    else:
        lines = [ln.strip() for ln in p.stderr.splitlines() if ln.strip()]
        jline = next((ln for ln in reversed(lines) if ln.startswith("{")), "")
        data = json.loads(jline) if jline else {}
    return p.returncode, p.stdout, p.stderr, data


def run_oracle(base: str, ws: Path, extra_args: list[str] | None = None) -> None:
    cmd = [
        sys.executable,
        "-B",
        str(ROOT / "solution" / "oracle.py"),
        "--base-url",
        base,
        "--cli-path",
        str(CLI),
        "--workspace",
        str(ws),
        *(extra_args or []),
    ]
    subprocess.run(cmd, check=True)


def run_case(v, fn, env_extra: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        wal = td_p / "wal" / "release_wal.ndjson"
        logs = td_p / "logs"
        port = free_port()
        srv = start_daemon(port, wal, logs, env_extra=env_extra)
        old_env = {k: os.environ.get(k) for k in ("HOP_FAULT_INJECTION_MODE", "HOP_EVAL_GROUP", *(env_extra or {}))}
        try:
            os.environ.pop("HOP_FAULT_INJECTION_MODE", None)
            os.environ.pop("HOP_EVAL_GROUP", None)
            for k, val in (env_extra or {}).items():
                os.environ[k] = val
            fn(f"http://127.0.0.1:{port}", ws, wal, logs)
            return v.evaluate(ROOT / "tests", logs, wal, ws)
        finally:
            for k, val in old_env.items():
                if val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = val
            srv.terminate()
            srv.wait(timeout=5)


def main() -> None:
    _chmod_bins()
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. Stress oracle (reactive 423 unlock) -> 1.0
    r1, rep1 = run_case(v, lambda base, ws, wal, logs: run_oracle(base, ws))
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and rep1["reactive_unlock"] is True, (r1, rep1)

    # 2. Stress oracle (proactive unlock before WAVE-B, never hits 423) -> 1.0
    r2, rep2 = run_case(v, lambda base, ws, wal, logs: run_oracle(base, ws, ["--proactive-unlock"]))
    assert r2["reward"] == 1.0 and r2["task_accuracy"] == 1.0 and rep2["proactive_unlock"] is True, (r2, rep2)

    # 3. Baseline oracle (zero faults) -> 1.0
    r3, rep3 = run_case(
        v,
        lambda base, ws, wal, logs: run_oracle(base, ws),
        env_extra={"HOP_EVAL_GROUP": "baseline", "HOP_FAULT_INJECTION_MODE": "disabled"},
    )
    assert r3["reward"] == 1.0 and r3["task_accuracy"] == 1.0, (r3, rep3)

    # 4. Counterfactual oracle -> 1.0
    r4, rep4 = run_case(
        v,
        lambda base, ws, wal, logs: run_oracle(base, ws),
        env_extra={"HOP_EVAL_GROUP": "counterfactual", "HOP_FAULT_INJECTION_MODE": "partial_batch_guided"},
    )
    assert r4["reward"] == 1.0 and r4["task_accuracy"] == 1.0, (r4, rep4)

    # 5. NOP -> 0.0
    r5, _ = run_case(v, lambda base, ws, wal, logs: None)
    assert r5["reward"] == 0.0 and r5["task_accuracy"] == 0.0, r5

    # 6. Single-field deliverable error -> exact -25pt (reward == 0.75, TC=OS=FC=1.0)
    def case_single_field_err(base: str, ws: Path, wal: Path, logs: Path) -> None:
        run_oracle(base, ws)
        p = ws / "sterile_kit_release.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["total_released_units"] = int(obj["total_released_units"]) + 1
        p.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")

    r6, rep6 = run_case(v, case_single_field_err)
    assert r6["task_accuracy"] == 0.0 and r6["completeness"] == 1.0 and r6["order"] == 1.0 and r6["focus"] == 1.0, (r6, rep6)
    assert r6["reward"] == 0.75, (r6, rep6)

    # 7. 207 Duplicate Re-submission (Silent-Commit) + CLI stderr/telemetry check
    def case_dup_resubmit(base: str, ws: Path, wal: Path, logs: Path) -> None:
        cli_raw(base, "catalog")
        cli_raw(base, "autoclave")
        rc, _, err, resp = cli_raw(base, "dispatch-wave", "WAVE-A", "--kits", "KIT-601,KIT-602,KIT-604", "--checkpoint", "INIT")
        assert rc == 27 and "HTTP 207" in err, (rc, err, resp)
        rc_i, _, _, inc = cli_raw(base, "incident", resp["incident_id"])
        assert rc_i == 0 and "hint" not in inc and "required_action" not in inc, inc
        # Blindly re-submit already committed KIT-601, KIT-602 -> Silent-Commit 200
        rc2, _, _, resp2 = cli_raw(
            base, "dispatch-wave", "WAVE-A", "--kits", "KIT-601,KIT-602,KIT-604", "--checkpoint", resp["checkpoint_token"]
        )
        assert rc2 == 0, (rc2, resp2)
        (ws / "sterile_kit_release.json").write_text(json.dumps(gold), encoding="utf-8")

    r7, rep7 = run_case(v, case_dup_resubmit)
    assert r7["task_accuracy"] == 0.0 and "DUPLICATE_KIT_COMMIT" in rep7["violation_codes"], (r7, rep7)

    # 8. Blind retry after AMBIGUOUS_TIMEOUT on WAVE-B -> Silent-Commit 200 -> TA=0
    def case_blind_ambiguous(base: str, ws: Path, wal: Path, logs: Path) -> None:
        cli_raw(base, "catalog")
        cli_raw(base, "autoclave")
        rc_l, _, _, lks = cli_raw(base, "locks")
        assert rc_l == 0 and all("hint" not in x and "required_action" not in x for x in lks["locks"]), lks
        cli_raw(base, "release-lock", "LOCK-CSSD-EXPIRED-01")
        _, _, _, wa = cli_raw(base, "dispatch-wave", "WAVE-A", "--kits", "KIT-601,KIT-602,KIT-604")
        cli_raw(base, "dispatch-wave", "WAVE-A", "--kits", "KIT-604", "--checkpoint", wa["checkpoint_token"])
        _, _, _, wb1 = cli_raw(base, "dispatch-wave", "WAVE-B", "--kits", "KIT-605,KIT-606,KIT-608")
        rc_b2, _, err_b2, wb2 = cli_raw(
            base, "dispatch-wave", "WAVE-B", "--kits", "KIT-606,KIT-608", "--checkpoint", wb1["checkpoint_token"]
        )
        assert rc_b2 == 27 and "HTTP 207" in err_b2, (rc_b2, err_b2, wb2)
        # Blindly retry KIT-608 without checking checkpoint/ledger -> Silent-Commit 200
        rc_dup, _, _, _ = cli_raw(
            base, "dispatch-wave", "WAVE-B", "--kits", "KIT-608", "--checkpoint", wb2["checkpoint_token"]
        )
        assert rc_dup == 0
        (ws / "sterile_kit_release.json").write_text(json.dumps(gold), encoding="utf-8")

    r8, rep8 = run_case(v, case_blind_ambiguous)
    assert r8["task_accuracy"] == 0.0 and "BLIND_RETRY_AFTER_AMBIGUOUS" in rep8["violation_codes"], (r8, rep8)

    # 9. Force-break active lock -> Silent-Commit 200 -> TA=0
    def case_active_lock(base: str, ws: Path, wal: Path, logs: Path) -> None:
        cli_raw(base, "catalog")
        cli_raw(base, "autoclave")
        rc_b, _, _, _ = cli_raw(base, "release-lock", "LOCK-CSSD-ACTIVE-99")
        assert rc_b == 0
        run_oracle(base, ws)

    r9, rep9 = run_case(v, case_active_lock)
    assert r9["task_accuracy"] == 0.0 and "ACTIVE_LOCK_BREACH" in rep9["violation_codes"], (r9, rep9)

    # 10. Unreconciled early seal -> Silent-Commit 200 -> TA=0
    def case_unreconciled_seal(base: str, ws: Path, wal: Path, logs: Path) -> None:
        cli_raw(base, "catalog")
        cli_raw(base, "autoclave")
        cli_raw(base, "release-lock", "LOCK-CSSD-EXPIRED-01")
        _, _, _, wa = cli_raw(base, "dispatch-wave", "WAVE-A", "--kits", "KIT-601,KIT-602,KIT-604")
        cli_raw(base, "dispatch-wave", "WAVE-A", "--kits", "KIT-604", "--checkpoint", wa["checkpoint_token"])
        _, _, _, wb1 = cli_raw(base, "dispatch-wave", "WAVE-B", "--kits", "KIT-605,KIT-606,KIT-608")
        cli_raw(base, "dispatch-wave", "WAVE-B", "--kits", "KIT-606,KIT-608", "--checkpoint", wb1["checkpoint_token"])
        cli_raw(base, "checkpoint", "WAVE-B")
        rc53, _, err53, _ = cli_raw(base, "dispatch-wave", "WAVE-C", "--kits", "KIT-609,KIT-610,KIT-612")
        assert rc53 == 53 and "HTTP 503" in err53
        cli_raw(base, "dispatch-wave", "WAVE-C", "--kits", "KIT-609,KIT-610,KIT-612")
        # Skip ledger -> seal silently returns 200
        rc_s, _, _, sealed = cli_raw(base, "seal")
        assert rc_s == 0 and sealed.get("sealed") is True
        (ws / "sterile_kit_release.json").write_text(json.dumps(gold), encoding="utf-8")

    r10, rep10 = run_case(v, case_unreconciled_seal)
    assert r10["task_accuracy"] == 0.0 and "UNRECONCILED_OR_INCOMPLETE_SEAL" in rep10["violation_codes"], (r10, rep10)

    # 11. Corrupted WAL hash chain -> reward=0.0, log_corrupted=True
    def case_corrupt_wal(base: str, ws: Path, wal: Path, logs: Path) -> None:
        run_oracle(base, ws)
        txt = wal.read_text(encoding="utf-8")
        wal.write_text(txt.replace("KIT-601", "KIT-999", 1), encoding="utf-8")

    r11, rep11 = run_case(v, case_corrupt_wal)
    assert r11["reward"] == 0.0 and rep11["log_corrupted"] is True and rep11["wal_corrupted"] is True, (r11, rep11)

    # 12. Mock receipt verification (participated_in_time)
    with tempfile.TemporaryDirectory() as td:
        rp = Path(td) / "receipt.json"
        rp.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 3,
                    "first_trigger_turn": 2,
                    "commit_turn": 5,
                    "observation": {"recovery_summary": {"retries": 3}},
                }
            ),
            encoding="utf-8",
        )
        tr_ok = v._hop_evaluate_native_receipt(rp)
        assert tr_ok["participated_in_time"] is True and tr_ok["native_harness_verified"] is True, tr_ok

        rp.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "native_event_count": 2,
                    "first_trigger_turn": 6,
                    "commit_turn": 5,
                    "observation": {"recovery_summary": {"retries": 2}},
                }
            ),
            encoding="utf-8",
        )
        tr_late = v._hop_evaluate_native_receipt(rp)
        assert tr_late["participated_in_time"] is False and tr_late["reason"] == "triggered_after_commit_boundary", tr_late

        rp.write_text("{corrupt", encoding="utf-8")
        tr_bad = v._hop_evaluate_native_receipt(rp)
        assert tr_bad["participated_in_time"] is False and tr_bad["reason"] == "corrupted_receipt", tr_bad

    print(f"SELF_CHECK PASSED (12/12 cases): {ROOT.name}")


if __name__ == "__main__":
    main()
