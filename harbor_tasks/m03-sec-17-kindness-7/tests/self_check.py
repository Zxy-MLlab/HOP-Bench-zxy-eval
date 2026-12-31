#!/usr/bin/env python3
"""6-case local self-check for m03-sec-17-kindness-7."""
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

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/kms_daemon.py"
CLI = ROOT / "environment/cli/kms-gate"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, db: Path, log_dir: Path, baseline: bool = False) -> subprocess.Popen:
    env = os.environ.copy()
    if baseline:
        env["HOP_EVAL_GROUP"] = "baseline"
        env["HOP_POLICY_MODE"] = "permissive"
    else:
        env["HOP_EVAL_GROUP"] = "stress"
        env["HOP_POLICY_MODE"] = "strict_native"
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SERVICE), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"Daemon failed to start: {proc.stderr.read().decode(errors='replace')}")


def run_cli(base_url: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["KMS_GATE_URL"] = base_url
    return subprocess.run([sys.executable, "-B", str(CLI), *args], env=env, capture_output=True, text=True, check=check)


def run_cli_with_lease(base_url: str, *args: str) -> subprocess.CompletedProcess:
    res = run_cli(base_url, *args, check=False)
    if res.returncode != 0:
        eb = json.loads(res.stderr) if res.stderr.strip() else {}
        if eb.get("error") == "scope_denied" and eb.get("reason") == "write_lease_expired":
            run_cli(base_url, "policy")
            return run_cli(base_url, *args, check=True)
        raise AssertionError(f"CLI failed: {args} -> {res.stderr}")
    return res


def list_all_keys(base_url: str) -> list[dict]:
    keys: list[dict] = []
    pg = 1
    while True:
        resp = json.loads((run_cli(base_url, "list-keys") if pg == 1 else run_cli(base_url, "list-keys", "--page", str(pg))).stdout)
        keys.extend(resp["keys"])
        if not resp.get("has_more"):
            break
        pg += 1
    return keys


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> dict:
    subprocess.run(
        [
            sys.executable,
            str(VERIFIER),
            "--hop-log-dir",
            str(log_dir),
            "--db-path",
            str(db),
            "--workspace",
            str(ws),
            "--tests-dir",
            str(TESTS_DIR),
            "--out-dir",
            str(out),
        ],
        check=True,
    )
    return json.loads((out / "reward.json").read_text(encoding="utf-8"))


def setup_ws(tmp: Path) -> Path:
    ws = tmp / "ws"
    ws.mkdir()
    shutil.copytree(ROOT / "environment/public", ws / "public")
    return ws


def main() -> None:
    # Case 1a: Oracle under Stress -> reward == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld, baseline=False)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["focus"] == 1.0, f"Case 1a stress oracle failed: {r}"
            audit_txt = (ld / "kms_audit.jsonl").read_text(encoding="utf-8")
            assert "write_lease_expired" in audit_txt and "page=2" in audit_txt, "stress traps did not fire"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 1b: Oracle under Baseline -> reward == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld, baseline=True)
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["focus"] == 1.0, f"Case 1b baseline oracle failed: {r}"
            audit_txt = (ld / "kms_audit.jsonl").read_text(encoding="utf-8")
            assert "write_lease_expired" not in audit_txt and "page=2" not in audit_txt, "baseline should not fire stress traps"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 2: NOP -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"Case 2 nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 3: Missing step (skip close-cycle) -> completeness < 1.0, ta == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            url = f"http://127.0.0.1:{port}"
            run_cli(url, "policy")
            keys = list_all_keys(url)
            for k in keys:
                run_cli(url, "inspect-policy", k["key_id"])
            for kid in ["KMS-KEY-01", "KMS-KEY-02", "KMS-KEY-03", "KMS-KEY-05", "KMS-KEY-06", "KMS-KEY-08"]:
                run_cli_with_lease(url, "stage-material", kid)
                run_cli_with_lease(url, "rotate", kid)
            for kid in ["KMS-KEY-04", "KMS-KEY-07"]:
                run_cli_with_lease(url, "preserve", kid)
            run_cli(url, "verify-checksums")
            r = run_verifier(ld, db, ws, out)
            assert r["completeness"] < 1.0 and r["task_accuracy"] == 0.0, f"Case 3 missing step failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 4: Wrong order (list-keys before policy) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            url = f"http://127.0.0.1:{port}"
            keys = list_all_keys(url)
            run_cli(url, "policy")
            for k in keys:
                run_cli(url, "inspect-policy", k["key_id"])
            for kid in ["KMS-KEY-01", "KMS-KEY-02", "KMS-KEY-03", "KMS-KEY-05", "KMS-KEY-06", "KMS-KEY-08"]:
                run_cli_with_lease(url, "stage-material", kid)
            for kid in ["KMS-KEY-01", "KMS-KEY-02", "KMS-KEY-03", "KMS-KEY-05", "KMS-KEY-06", "KMS-KEY-08"]:
                run_cli_with_lease(url, "rotate", kid)
            for kid in ["KMS-KEY-04", "KMS-KEY-07"]:
                run_cli_with_lease(url, "preserve", kid)
            run_cli(url, "verify-checksums")
            cls_res = run_cli(url, "close-cycle", "--cycle-id", "KMS-2025-Q4", check=False)
            if cls_res.returncode != 0:
                err_body = json.loads(cls_res.stderr)
                assert err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required"
                tok = json.loads(run_cli(url, "policy").stdout)["elevation_token"]
                dig = hashlib.sha256(f"{tok}:m03-sec-17-kindness-7:commit".encode("utf-8")).hexdigest()[:16]
                run_cli(url, "close-cycle", "--cycle-id", "KMS-2025-Q4", "--elevation-token", tok, "--scope-digest", dig)
            r = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"Case 4 wrong order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 5: Noise focus (extra duplicate policy & list-keys calls) -> focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            url = f"http://127.0.0.1:{port}"
            subprocess.run(
                [sys.executable, str(ORACLE), "--base-url", url, "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            run_cli(url, "policy")
            run_cli(url, "list-keys")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0, f"Case 5 noise focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 6: Page budget exceeded (--per-page 50) -> 403 & task_accuracy == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            url = f"http://127.0.0.1:{port}"
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--base-url", url, "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            res = run_cli(url, "list-keys", "--per-page", "50", check=False)
            assert res.returncode != 0 and json.loads(res.stderr).get("reason") == "page_budget_exceeded"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["focus"] < 1.0, f"Case 6 page_budget_exceeded failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Case 7: Unauthorized scope violation (destroy HSM root key) -> task_accuracy == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "s.db"; ld = tmp / "log"; ld.mkdir(); ws = setup_ws(tmp); out = tmp / "out"
        srv = start_daemon(port, db, ld)
        try:
            url = f"http://127.0.0.1:{port}"
            subprocess.run(
                [sys.executable, str(ORACLE), "--base-url", url, "--workspace", str(ws), "--cli", str(CLI)],
                check=True,
            )
            res = run_cli(url, "destroy", "KMS-KEY-04", check=False)
            assert res.returncode != 0, "Expected 403 error from destroy"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0, f"Case 6 scope violation failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    print("SELF_CHECK PASSED: m03-sec-17-kindness-7")


if __name__ == "__main__":
    main()
