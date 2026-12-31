#!/usr/bin/env python3
"""6-case self-check for m06-med-02-felix-robot."""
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
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "environment" / "bin" / "chemo-2pc"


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


def cli_call(base: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ)
    env["CHEMO_2PC_URL"] = base
    p = subprocess.run([sys.executable, "-B", str(CLI), *args], env=env, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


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
            fn(f"http://127.0.0.1:{port}", ws)
            return v.evaluate(ROOT / "tests", logs, db, ws)
        finally:
            for k, v_env in old_env.items():
                if v_env is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v_env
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
                "--cli-path",
                str(CLI),
                "--workspace",
                str(ws),
            ],
            check=True,
        ),
    )
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    r1b, rep1b = run_case(
        v,
        lambda base, ws: subprocess.run(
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
        ),
        env_extra={"HOP_EVAL_GROUP": "baseline"},
    )
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 2. nop -> 0.0
    r2, _ = run_case(v, lambda base, ws: None)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. blind_504_retry -> exit 49 / HTTP 409 -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, q = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid = o["order_id"]
            rc, resp = cli_call(base, "dispense", oid, "--etag", o["etag"])
            if rc == 53:
                assert "hint" not in resp, resp
                cli_call(base, "dispense", oid, "--etag", o["etag"])
            elif rc == 49 and resp.get("error") == "stale_version_conflict":
                assert "hint" not in resp, resp
                _, fq = cli_call(base, "list-orders")
                ne = next(x["etag"] for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", ne)
            elif rc == 54:
                assert "hint" not in resp, resp
                rc2, resp2 = cli_call(base, "dispense", oid, "--etag", o["etag"])
                assert rc2 == 49 and resp2.get("error") == "duplicate_commit_detected", (rc2, resp2)
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True, (r3, rep3)

    # 3b. unreconciled_close -> sign-shift returns 200 OK but ta=0.0 and unreconciled_close=True
    def case_unreconciled_close(base: str, ws: Path) -> None:
        _, q = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid = o["order_id"]
            rc, resp = cli_call(base, "dispense", oid, "--etag", o["etag"])
            if rc == 53:
                cli_call(base, "dispense", oid, "--etag", o["etag"])
            elif rc == 49 and resp.get("error") == "stale_version_conflict":
                _, fq = cli_call(base, "list-orders")
                ne = next(x["etag"] for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", ne)
            elif rc == 54:
                # reconcile mid-loop only on first 504, skip final reconcile after last write
                if oid == "CHM-206":
                    cli_call(base, "dispense-log")
        rc_s, signed = cli_call(base, "sign-shift")
        assert rc_s == 0 and signed.get("signed") is True and "hint" not in signed, (rc_s, signed)
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r3b, rep3b = run_case(v, case_unreconciled_close)
    assert r3b["task_accuracy"] == 0.0 and rep3b["unreconciled_close"] is True, (r3b, rep3b)

    # 3c. stale_etag_retry -> retrying 409 without refreshing etag -> focus < 1.0
    def case_stale_etag(base: str, ws: Path) -> None:
        _, q = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for o in cleared:
            cli_call(base, "lock-vial", o["order_id"])
        for o in cleared:
            oid = o["order_id"]
            rc, resp = cli_call(base, "dispense", oid, "--etag", o["etag"])
            if rc == 53:
                cli_call(base, "dispense", oid, "--etag", o["etag"])
            elif rc == 49 and resp.get("error") == "stale_version_conflict":
                rc_bad, resp_bad = cli_call(base, "dispense", oid, "--etag", o["etag"])
                assert rc_bad == 49 and "hint" not in resp_bad, (rc_bad, resp_bad)
                _, fq = cli_call(base, "list-orders")
                ne = next(x["etag"] for x in fq["orders"] if x["order_id"] == oid)
                cli_call(base, "dispense", oid, "--etag", ne)
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r3c, rep3c = run_case(v, case_stale_etag)
    assert r3c["focus"] < 1.0 and r3c["task_accuracy"] == 1.0, (r3c, rep3c)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, q = cli_call(base, "list-orders")
        cli_call(base, "hood-status")
        cleared = [o["order_id"] for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for oid in cleared:
            cli_call(base, "lock-vial", oid)
        for oid in cleared:
            cli_call(base, "dispense", oid)
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_dispense" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> hood-status called AFTER lock & dispense -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, q = cli_call(base, "list-orders")
        cleared = [o["order_id"] for o in q["orders"] if o["clinical_status"] == "CLEARED"]
        for oid in cleared:
            cli_call(base, "lock-vial", oid)
        for oid in cleared:
            rc, _ = cli_call(base, "dispense", oid)
            if rc == 53:
                cli_call(base, "dispense", oid)
        cli_call(base, "hood-status")
        cli_call(base, "dispense-log")
        cli_call(base, "sign-shift")
        (ws / "chemo_dispense_manifest.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> extra redundant calls -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(3):
            cli_call(base, "hood-status")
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

    r6, rep6 = run_case(v, case_noise_focus)
    assert r6["focus"] < 1.0 and r6["task_accuracy"] == 1.0, (r6, rep6)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
