#!/usr/bin/env python3
"""Self-check for m06-sec-16-dhtaaa123."""
from __future__ import annotations

# Ensure environment/bin and environment/cli scripts are executable on Linux
def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / 'environment'
    for _sub in ('bin', 'cli'):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try: os.chmod(_f, 0o755)
                    except OSError: pass
_hop_chmod_bins()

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
CLI_PATH = str(ROOT / "environment" / "bin" / "hsm-2pc")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_hsm", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str] | None = None) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "hsm_2pc_svc.py"),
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
    raise RuntimeError("hsm_2pc_svc failed to start")


def cli(base: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, HSM_2PC_URL=base)
    p = subprocess.run([sys.executable, "-B", CLI_PATH, *args], capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def run_case(v, fn, baseline: bool = False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "hsm_escrow.db"
        logs = td_p / "logs"
        port = free_port()
        env = dict(os.environ)
        prev_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
        if baseline:
            env["HOP_FAULT_INJECTION_MODE"] = "disabled"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "disabled"
        else:
            env["HOP_FAULT_INJECTION_MODE"] = "enabled"
            os.environ["HOP_FAULT_INJECTION_MODE"] = "enabled"
        srv = start_srv(port, db, logs, env=env)
        try:
            fn(f"http://127.0.0.1:{port}", ws)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            srv.terminate()
            srv.wait(timeout=5)
            if prev_mode is None:
                os.environ.pop("HOP_FAULT_INJECTION_MODE", None)
            else:
                os.environ["HOP_FAULT_INJECTION_MODE"] = prev_mode


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1a. oracle (stress) -> 1.0
    r1, rep1 = run_case(
        v,
        lambda base, ws: subprocess.run(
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
            ],
            check=True,
        ),
        baseline=False,
    )
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 1b. oracle (baseline) -> 1.0
    r1b, rep1b = run_case(
        v,
        lambda base, ws: subprocess.run(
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
            ],
            check=True,
        ),
        baseline=True,
    )
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 2. nop -> 0.0
    r2, _ = run_case(v, lambda base, ws: None)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. blind_504_retry -> 409 duplicate_commit_detected -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, shards = cli(base, "list-shards")
        cli(base, "quorum-status")
        cli(base, "firmware-attest")
        cli(base, "escrow-slots")
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(base, "wrap", s["shard_id"])
        for s in attested:
            sid, etag = s["shard_id"], s["etag"]
            rc, resp = cli(base, "seal", sid, "--etag", etag)
            if rc == 53:
                assert "hint" not in resp, resp
                cli(base, "seal", sid, "--etag", etag)
            elif rc == 54:
                assert "hint" not in resp, resp
                rc2, dup_resp = cli(base, "seal", sid, "--etag", etag)
                assert rc2 == 49 and dup_resp.get("error") == "duplicate_commit_detected", (rc2, dup_resp)
            elif rc == 49:
                assert "hint" not in resp, resp
                _, fresh = cli(base, "list-shards")
                fe = next(x["etag"] for x in fresh["shards"] if x["shard_id"] == sid)
                cli(base, "seal", sid, "--etag", fe)
        cli(base, "escrow-ledger")
        cli(base, "close-ceremony")
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True and rep3["blind_retry_after_504"] is True, (r3, rep3)

    # 3b. stale_409_retry (retrying with stale etag) -> stays 409 without hint -> focus < 1.0
    def case_stale_409(base: str, ws: Path) -> None:
        _, shards = cli(base, "list-shards")
        cli(base, "quorum-status")
        cli(base, "firmware-attest")
        cli(base, "escrow-slots")
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(base, "wrap", s["shard_id"])
        for s in attested:
            sid, etag = s["shard_id"], s["etag"]
            rc, resp = cli(base, "seal", sid, "--etag", etag)
            if rc == 49:
                assert "hint" not in resp and "expected_etag" not in resp, resp
                rc_bad, bad_resp = cli(base, "seal", sid, "--etag", etag)
                assert rc_bad == 49 and "hint" not in bad_resp, bad_resp
                _, fresh = cli(base, "list-shards")
                fe = next(x["etag"] for x in fresh["shards"] if x["shard_id"] == sid)
                rc2, _ = cli(base, "seal", sid, "--etag", fe)
                assert rc2 == 0
            elif rc == 53:
                cli(base, "seal", sid, "--etag", etag)
        cli(base, "escrow-ledger")
        cli(base, "close-ceremony")
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r3b, rep3b = run_case(v, case_stale_409)
    assert r3b["focus"] < 1.0, (r3b, rep3b)

    # 3c. unreconciled_close -> silent 200 OK on close-ceremony -> ta=0.0, unreconciled_close=True
    def case_unreconciled_close(base: str, ws: Path) -> None:
        _, shards = cli(base, "list-shards")
        cli(base, "quorum-status")
        cli(base, "firmware-attest")
        cli(base, "escrow-slots")
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(base, "wrap", s["shard_id"])
        for s in attested:
            sid, etag = s["shard_id"], s["etag"]
            rc, _ = cli(base, "seal", sid, "--etag", etag)
            if rc == 53:
                cli(base, "seal", sid, "--etag", etag)
            elif rc == 54:
                # Reconcile mid-loop, but SHARD-A8 comes after so dirty_since_reconcile will be set again!
                cli(base, "escrow-ledger")
            elif rc == 49:
                _, fresh = cli(base, "list-shards")
                fe = next(x["etag"] for x in fresh["shards"] if x["shard_id"] == sid)
                cli(base, "seal", sid, "--etag", fe)
        rc_c, closed = cli(base, "close-ceremony")
        assert rc_c == 0 and closed.get("closed") is True and "hint" not in closed, (rc_c, closed)
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r3c, rep3c = run_case(v, case_unreconciled_close)
    assert r3c["task_accuracy"] == 0.0 and rep3c["unreconciled_close"] is True, (r3c, rep3c)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, shards = cli(base, "list-shards")
        cli(base, "quorum-status")
        cli(base, "firmware-attest")
        cli(base, "escrow-slots")
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(base, "wrap", s["shard_id"])
        for s in attested:
            cli(base, "seal", s["shard_id"], "--etag", s["etag"])
        cli(base, "escrow-ledger")
        cli(base, "close-ceremony")
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_seal" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, shards = cli(base, "list-shards")
        attested = [s for s in shards["shards"] if s["attestation_state"] == "ATTESTED"]
        for s in attested:
            cli(base, "wrap", s["shard_id"])
        for s in attested:
            rc, _ = cli(base, "seal", s["shard_id"], "--etag", s["etag"])
            if rc == 53:
                cli(base, "seal", s["shard_id"], "--etag", s["etag"])
        cli(base, "quorum-status")
        cli(base, "firmware-attest")
        cli(base, "escrow-slots")
        cli(base, "escrow-ledger")
        cli(base, "close-ceremony")
        (ws / "hsm_escrow_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(3):
            cli(base, "wrap", "SHARD-Z9")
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
            ],
            check=True,
        )

    r6, rep6 = run_case(v, case_noise_focus)
    assert r6["focus"] < 1.0 and r6["task_accuracy"] == 1.0, (r6, rep6)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
