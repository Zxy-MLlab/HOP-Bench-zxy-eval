#!/usr/bin/env python3
"""6-case self-check for m06-sec-18-kindness-7."""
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
CLI_PATH = str(ROOT / "environment" / "bin" / "adm-2pc")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_adm", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "adm_2pc_svc.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db-path",
            str(db),
            "--log-dir",
            str(log_dir),
        ]
    )
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError("adm_2pc_svc failed to start")


def cli(base: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, ADM_2PC_URL=base)
    p = subprocess.run([sys.executable, "-B", CLI_PATH, *args], capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def run_case(v, fn):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "adm_policy.db"
        logs = td_p / "logs"
        port = free_port()
        srv = start_srv(port, db, logs)
        try:
            fn(f"http://127.0.0.1:{port}", ws)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            srv.terminate()
            srv.wait(timeout=5)


def main() -> None:
    v = load_verifier()
    gold = json.loads((ROOT / "tests" / "ground_truth.json").read_text(encoding="utf-8"))

    # 1. oracle -> 1.0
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
    )
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 2. nop -> 0.0
    r2, _ = run_case(v, lambda base, ws: None)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. blind_504_retry -> 409 duplicate -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, pols = cli(base, "list-policies")
        cli(base, "webhook-health")
        cli(base, "schema-version")
        cli(base, "dry-run-lint")
        valid = [p["policy_id"] for p in pols["policies"] if p["validation_status"] == "STAGED_VALID"]
        for pid in valid:
            cli(base, "prepare", pid)
        for pid in valid:
            rc, _ = cli(base, "push", pid)
            if rc in (53, 54):
                rc2, _ = cli(base, "push", pid)
                if pid == "POL-06":
                    assert rc2 == 49
        cli(base, "push-ledger")
        cli(base, "verify-enforcement")
        cli(base, "lock-rollout")
        (ws / "admission_push_audit.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True, (r3, rep3)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, pols = cli(base, "list-policies")
        cli(base, "webhook-health")
        cli(base, "schema-version")
        cli(base, "dry-run-lint")
        valid = [p["policy_id"] for p in pols["policies"] if p["validation_status"] == "STAGED_VALID"]
        for pid in valid:
            cli(base, "prepare", pid)
        for pid in valid:
            cli(base, "push", pid)
        cli(base, "push-ledger")
        cli(base, "verify-enforcement")
        cli(base, "lock-rollout")
        (ws / "admission_push_audit.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_push" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, pols = cli(base, "list-policies")
        valid = [p["policy_id"] for p in pols["policies"] if p["validation_status"] == "STAGED_VALID"]
        for pid in valid:
            cli(base, "prepare", pid)
        for pid in valid:
            rc, _ = cli(base, "push", pid)
            if rc == 53:
                cli(base, "push", pid)
        cli(base, "webhook-health")
        cli(base, "schema-version")
        cli(base, "dry-run-lint")
        cli(base, "push-ledger")
        cli(base, "verify-enforcement")
        cli(base, "lock-rollout")
        (ws / "admission_push_audit.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(3):
            cli(base, "prepare", "POL-99")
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
