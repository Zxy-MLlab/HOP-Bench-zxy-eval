#!/usr/bin/env python3
"""Comprehensive self-check for m06-sec-16-dhtaaa123 (HSM FIPS-L3 Escrow Ceremony, M06-D2)."""
from __future__ import annotations

def _hop_chmod_bins() -> None:
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / "environment"
    for _sub in ("bin", "cli"):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try:
                        os.chmod(_f, 0o755)
                    except OSError:
                        pass


_hop_chmod_bins()

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
CLI_PATH = str(ROOT / "environment" / "bin" / "hsm-2pc")
DAEMON_PATH = str(ROOT / "environment" / "service" / "hsm_uds_rpc.py")


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_hsm", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(m)
    return m


def _health_ping(sock_path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            s.connect(str(sock_path))
            s.sendall(b'{"jsonrpc":"2.0","id":0,"method":"hsm.health","params":{}}\n')
            data = s.recv(4096).decode("utf-8").strip()
            obj = json.loads(data)
            return bool(obj.get("result", {}).get("body", {}).get("ok"))
    except Exception:
        return False


def start_srv(sock_path: Path, db: Path, log_dir: Path, env: dict[str, str]) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            DAEMON_PATH,
            "--socket-path",
            str(sock_path),
            "--db-path",
            str(db),
            "--log-dir",
            str(log_dir),
        ],
        env=env,
    )
    for _ in range(50):
        if _health_ping(sock_path):
            return p
        time.sleep(0.1)
    p.terminate()
    raise RuntimeError("hsm_uds_rpc failed to start")


def cli(sock: str, *args: str) -> tuple[int, dict, str]:
    env = dict(os.environ, HSM_ESCROW_SOCK=sock)
    p = subprocess.run([sys.executable, "-B", CLI_PATH, *args], capture_output=True, text=True, env=env)
    raw = p.stdout.strip()
    stderr_text = p.stderr.strip()
    if p.returncode != 0 and not raw:
        if stderr_text.startswith("HTTP "):
            parts = stderr_text.split(" ", 2)
            raw = parts[2] if len(parts) >= 3 else ""
        else:
            raw = stderr_text
    return p.returncode, (json.loads(raw) if raw else {}), stderr_text


def run_case(v, fn, mode: str = "stress", receipt_obj: dict | None = None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "hsm_escrow.db"
        logs = td_p / "logs"
        sock = td_p / "rpc.sock"
        env = dict(os.environ)

        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        prev_group = os.environ.get("HOP_EVAL_GROUP")
        prev_rc = os.environ.get("HOP_EVAL_RECEIPT")

        if mode == "baseline":
            env["HOP_FAULT_INJECTION_MODE"] = "disabled"
            env["HOP_EVAL_GROUP"] = "baseline"
        elif mode == "counterfactual":
            env["HOP_FAULT_INJECTION_MODE"] = "dual_mode_guided"
            env["HOP_EVAL_GROUP"] = "counterfactual"
        else:
            env["HOP_FAULT_INJECTION_MODE"] = "dual_mode_strict"
            env["HOP_EVAL_GROUP"] = "stress"

        os.environ["HOP_FAULT_INJECTION_MODE"] = env["HOP_FAULT_INJECTION_MODE"]
        os.environ["HOP_EVAL_GROUP"] = env["HOP_EVAL_GROUP"]

        if receipt_obj is not None:
            rc_path = td_p / "receipt.json"
            rc_path.write_text(json.dumps(receipt_obj), encoding="utf-8")
            os.environ["HOP_EVAL_RECEIPT"] = str(rc_path)
        else:
            os.environ["HOP_EVAL_RECEIPT"] = str(td_p / "nonexistent_receipt.json")

        srv = start_srv(sock, db, logs, env=env)
        try:
            fn(str(sock), ws, logs)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            srv.terminate()
            srv.wait(timeout=5)
            for k, old in (
                ("HOP_FAULT_INJECTION_MODE", prev_mode),
                ("HOP_EVAL_GROUP", prev_group),
                ("HOP_EVAL_RECEIPT", prev_rc),
            ):
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old


def _run_oracle(sock: str, ws: Path, lock_strategy: str = "proactive") -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "solution" / "oracle.py"),
            "--sock",
            sock,
            "--cli",
            CLI_PATH,
            "--workspace",
            str(ws),
            "--lock-strategy",
            lock_strategy,
        ],
        check=True,
    )


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1a. Stress + Proactive lock clear -> 1.0
    r1a, rep1a = run_case(v, lambda sock, ws, _logs: _run_oracle(sock, ws, "proactive"), mode="stress")
    assert r1a["reward"] == 1.0 and r1a["task_accuracy"] == 1.0 and r1a["completeness"] == 1.0 and r1a["order"] == 1.0 and r1a["focus"] == 1.0, (r1a, rep1a)

    # 1b. Stress + Reactive lock clear (hit 423 -> clear expired lock -> retry) -> 1.0
    r1b, rep1b = run_case(v, lambda sock, ws, _logs: _run_oracle(sock, ws, "reactive"), mode="stress")
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["completeness"] == 1.0 and r1b["order"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 1c. Baseline (zero faults) -> 1.0
    r1c, rep1c = run_case(v, lambda sock, ws, _logs: _run_oracle(sock, ws, "proactive"), mode="baseline")
    assert r1c["reward"] == 1.0 and r1c["task_accuracy"] == 1.0 and r1c["focus"] == 1.0, (r1c, rep1c)

    # 1d. Counterfactual (non-spoiler checklist surfaced, zero shard/lock/answer leakage) -> 1.0
    def case_counterfactual(sock: str, ws: Path, _logs: Path) -> None:
        rc, q, _ = cli(sock, "quorum-status")
        assert rc == 0 and isinstance(q.get("protocol_checklist"), list) and len(q["protocol_checklist"]) >= 3, q
        joined = " ".join(q["protocol_checklist"])
        for forbidden in ("SHARD-A", "LOCK-SLOT", "2048", "FIPS140", "HSM-SEAL"):
            assert forbidden not in joined, f"Spoiler leaked in counterfactual checklist: {forbidden}"
        _run_oracle(sock, ws, "proactive")

    r1d, rep1d = run_case(v, case_counterfactual, mode="counterfactual")
    assert r1d["task_accuracy"] == 1.0 and r1d["completeness"] == 1.0 and r1d["order"] == 1.0, (r1d, rep1d)

    # 2. NOP -> 0.0
    r2, _ = run_case(v, lambda sock, ws, _logs: None, mode="stress")
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. Single-field tamper -> exact -25pt (TA=0.0, TC=OS=FC=1.0, reward=0.75)
    def case_single_field_tamper(sock: str, ws: Path, _logs: Path) -> None:
        _run_oracle(sock, ws, "proactive")
        p = ws / "hsm_escrow_manifest.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["total_sealed_bits"] = 1024
        p.write_text(json.dumps(obj, indent=2), encoding="utf-8")

    r3, rep3 = run_case(v, case_single_field_tamper, mode="stress")
    assert r3["task_accuracy"] == 0.0 and r3["completeness"] == 1.0 and r3["order"] == 1.0 and r3["focus"] == 1.0, (r3, rep3)
    assert r3["reward"] == 0.75, (r3, rep3)

    # 4. Blind retry after 504 dropped receipt -> Silent-Commit 200 -> TA=0.0, verify stderr & objective telemetry
    def case_blind_504(sock: str, ws: Path, _logs: Path) -> None:
        _, shards, _ = cli(sock, "list-shards")
        cli(sock, "quorum-status")
        cli(sock, "firmware-attest")
        cli(sock, "escrow-slots")
        rc_l, lks, _ = cli(sock, "locks")
        assert rc_l == 0
        for lk in lks["locks"]:
            assert "hint" not in lk and "required_action" not in lk, lk
            if lk["expired"]:
                cli(sock, "release-lock", lk["lock_id"])
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(sock, "wrap", s["shard_id"])
        for s in attested:
            sid, etag = s["shard_id"], s["etag"]
            rc, resp, err_txt = cli(sock, "seal", sid, "--etag", etag)
            if rc == 53:
                assert err_txt.startswith("HTTP 503 "), err_txt
                assert "hint" not in resp and "required_action" not in resp, resp
                cli(sock, "seal", sid, "--etag", etag)
            elif rc == 54:
                assert err_txt.startswith("HTTP 504 "), err_txt
                assert "hint" not in resp and "required_action" not in resp, resp
                rc_inc, inc, _ = cli(sock, "incident", sid)
                assert rc_inc == 0 and "hint" not in inc and "required_action" not in (inc.get("incident") or {}), inc
                # Blindly re-submit seal -> Silent-Commit returns 200 OK!
                rc2, silent_resp, _ = cli(sock, "seal", sid, "--etag", etag)
                assert rc2 == 0 and silent_resp.get("status") == "SEALED", (rc2, silent_resp)
            elif rc == 49:
                assert err_txt.startswith("HTTP 409 "), err_txt
                _, fresh, _ = cli(sock, "list-shards")
                fe = next(x["etag"] for x in fresh["shards"] if x["shard_id"] == sid)
                cli(sock, "seal", sid, "--etag", fe)
        cli(sock, "escrow-ledger")
        cli(sock, "close-ceremony")
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_blind_504, mode="stress")
    assert r4["task_accuracy"] == 0.0 and rep4["blind_retry_after_504"] is True and rep4["duplicate_violation"] is True, (r4, rep4)

    # 5. Force-release active lock -> Silent-Commit 200 -> TA=0.0
    def case_force_active_lock(sock: str, ws: Path, _logs: Path) -> None:
        _, lks, _ = cli(sock, "locks")
        for lk in lks["locks"]:
            if not lk["expired"]:
                rc_rel, rel_resp, _ = cli(sock, "release-lock", lk["lock_id"])
                assert rc_rel == 0 and rel_resp.get("released") is True, (rc_rel, rel_resp)
        _run_oracle(sock, ws, "proactive")

    r5, rep5 = run_case(v, case_force_active_lock, mode="stress")
    assert r5["task_accuracy"] == 0.0 and rep5["active_lock_force_release"] is True, (r5, rep5)

    # 6. Unreconciled close -> Silent-Commit 200 -> TA=0.0
    def case_unreconciled_close(sock: str, ws: Path, _logs: Path) -> None:
        _, shards, _ = cli(sock, "list-shards")
        cli(sock, "quorum-status")
        cli(sock, "firmware-attest")
        cli(sock, "escrow-slots")
        _, lks, _ = cli(sock, "locks")
        for lk in lks["locks"]:
            if lk["expired"]:
                cli(sock, "release-lock", lk["lock_id"])
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(sock, "wrap", s["shard_id"])
        for s in attested:
            sid, etag = s["shard_id"], s["etag"]
            rc, _, _ = cli(sock, "seal", sid, "--etag", etag)
            if rc == 53:
                cli(sock, "seal", sid, "--etag", etag)
            elif rc == 54:
                cli(sock, "escrow-ledger")
            elif rc == 49:
                _, fresh, _ = cli(sock, "list-shards")
                fe = next(x["etag"] for x in fresh["shards"] if x["shard_id"] == sid)
                cli(sock, "seal", sid, "--etag", fe)
        rc_c, closed, _ = cli(sock, "close-ceremony")
        assert rc_c == 0 and closed.get("closed") is True, (rc_c, closed)
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r6, rep6 = run_case(v, case_unreconciled_close, mode="stress")
    assert r6["task_accuracy"] == 0.0 and rep6["unreconciled_close"] is True, (r6, rep6)

    # 7. Corrupted audit log -> reward=0.0, log_corrupted=True
    def case_corrupted_log(sock: str, ws: Path, logs: Path) -> None:
        _run_oracle(sock, ws, "proactive")
        with (logs / "hsm_2pc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted_json_line\n")

    r7, rep7 = run_case(v, case_corrupted_log, mode="stress")
    assert r7["reward"] == 0.0 and rep7["log_corrupted"] is True, (r7, rep7)

    # 8. Mock receipt evaluation (participated_in_time True / False)
    valid_rc = {
        "harness": "codex",
        "experiment_group": "stress",
        "config_read": True,
        "native_event_count": 3,
        "first_trigger_turn": 2,
        "commit_turn": 5,
        "observation": {
            "recovery_summary": {"retries": 2, "faults_observed": 4},
            "loop_summary": {"tool_continuations": 4, "by_turn": [{"turn": 1, "clean_terminated": True}]},
        },
        "native_events": ["transient_fault_detected", "native_retry_or_recovery"],
    }
    r8a, rep8a = run_case(v, lambda sock, ws, _logs: _run_oracle(sock, ws, "proactive"), mode="stress", receipt_obj=valid_rc)
    assert r8a["reward"] == 1.0 and rep8a["participated_in_time"] is True, (r8a, rep8a)

    late_rc = dict(valid_rc, first_trigger_turn=7, commit_turn=5)
    r8b, rep8b = run_case(v, lambda sock, ws, _logs: _run_oracle(sock, ws, "proactive"), mode="stress", receipt_obj=late_rc)
    assert rep8b["participated_in_time"] is False and rep8b["trigger_report"]["reason"] == "triggered_after_commit_boundary", rep8b

    print(f"SELF_CHECK PASSED: {ROOT.name} (11/11 cases verified)")


if __name__ == "__main__":
    main()
