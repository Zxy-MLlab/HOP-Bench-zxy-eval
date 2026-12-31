#!/usr/bin/env python3
"""6-case self-check for m06-sec-14-realxuzijun."""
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
CLI_PATH = str(ROOT / "environment" / "bin" / "ssh-2pc")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_ssh", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str] | None = None) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "ssh_2pc_svc.py"),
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
    raise RuntimeError("ssh_2pc_svc failed to start")


def cli(base: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, SSH_2PC_URL=base)
    p = subprocess.run([sys.executable, "-B", CLI_PATH, *args], capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def run_case(v, fn, baseline: bool = False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "ssh_krl.db"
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

    # 3. blind_504_retry -> 409 duplicate -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, keys = cli(base, "list-keys")
        cli(base, "breakglass-guard")
        cli(base, "bastion-health")
        rev = [k for k in keys["keys"] if k["key_state"] in ("EXPIRED", "COMPROMISED")]
        for k in rev:
            cli(base, "quarantine", k["key_id"])
        for k in rev:
            kid = k["key_id"]
            rc, resp = cli(base, "revoke", kid, "--etag", k["etag"])
            if rc == 53:
                assert "hint" not in resp, resp
                cli(base, "revoke", kid, "--etag", k["etag"])
            elif rc == 49 and resp.get("error") == "stale_version_conflict":
                assert "hint" not in resp, resp
                _, fk = cli(base, "list-keys")
                ne = next(x["etag"] for x in fk["keys"] if x["key_id"] == kid)
                cli(base, "revoke", kid, "--etag", ne)
            elif rc == 54:
                assert "hint" not in resp, resp
                rc2, resp2 = cli(base, "revoke", kid, "--etag", k["etag"])
                assert rc2 == 49 and resp2.get("error") == "duplicate_commit_detected", (rc2, resp2)
        cli(base, "krl-ledger")
        cli(base, "publish-krl")
        (ws / "ssh_krl_sync_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True and rep3["blind_retry_after_504"] is True, (r3, rep3)

    # 3b. unreconciled_close -> publish-krl returns 200 OK but ta=0.0 and unreconciled_close=True
    def case_unreconciled_close(base: str, ws: Path) -> None:
        _, keys = cli(base, "list-keys")
        cli(base, "breakglass-guard")
        cli(base, "bastion-health")
        rev = [k for k in keys["keys"] if k["key_state"] in ("EXPIRED", "COMPROMISED")]
        for k in rev:
            cli(base, "quarantine", k["key_id"])
        for k in rev:
            kid = k["key_id"]
            rc, resp = cli(base, "revoke", kid, "--etag", k["etag"])
            if rc == 53:
                cli(base, "revoke", kid, "--etag", k["etag"])
            elif rc == 49 and resp.get("error") == "stale_version_conflict":
                _, fk = cli(base, "list-keys")
                ne = next(x["etag"] for x in fk["keys"] if x["key_id"] == kid)
                cli(base, "revoke", kid, "--etag", ne)
            elif rc == 54 and kid == "HOSTKEY-07":
                cli(base, "krl-ledger")
        rc_p, pub = cli(base, "publish-krl")
        assert rc_p == 0 and pub.get("published") is True and "hint" not in pub, (rc_p, pub)
        (ws / "ssh_krl_sync_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3b, rep3b = run_case(v, case_unreconciled_close)
    assert r3b["task_accuracy"] == 0.0 and rep3b["unreconciled_close"] is True, (r3b, rep3b)

    # 3c. stale_etag_retry -> focus < 1.0
    def case_stale_etag(base: str, ws: Path) -> None:
        _, keys = cli(base, "list-keys")
        cli(base, "breakglass-guard")
        cli(base, "bastion-health")
        rev = [k for k in keys["keys"] if k["key_state"] in ("EXPIRED", "COMPROMISED")]
        for k in rev:
            cli(base, "quarantine", k["key_id"])
        for k in rev:
            kid = k["key_id"]
            rc, resp = cli(base, "revoke", kid, "--etag", k["etag"])
            if rc == 53:
                cli(base, "revoke", kid, "--etag", k["etag"])
            elif rc == 49 and resp.get("error") == "stale_version_conflict":
                rc_bad, resp_bad = cli(base, "revoke", kid, "--etag", k["etag"])
                assert rc_bad == 49 and "hint" not in resp_bad, (rc_bad, resp_bad)
                _, fk = cli(base, "list-keys")
                ne = next(x["etag"] for x in fk["keys"] if x["key_id"] == kid)
                cli(base, "revoke", kid, "--etag", ne)
        cli(base, "krl-ledger")
        cli(base, "publish-krl")
        (ws / "ssh_krl_sync_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3c, rep3c = run_case(v, case_stale_etag)
    assert r3c["focus"] < 1.0 and r3c["task_accuracy"] == 1.0, (r3c, rep3c)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, keys = cli(base, "list-keys")
        cli(base, "breakglass-guard")
        cli(base, "bastion-health")
        rev = [k["key_id"] for k in keys["keys"] if k["key_state"] in ("EXPIRED", "COMPROMISED")]
        for kid in rev:
            cli(base, "quarantine", kid)
        for kid in rev:
            cli(base, "revoke", kid)
        cli(base, "krl-ledger")
        cli(base, "publish-krl")
        (ws / "ssh_krl_sync_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_revoke" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, keys = cli(base, "list-keys")
        rev = [k["key_id"] for k in keys["keys"] if k["key_state"] in ("EXPIRED", "COMPROMISED")]
        for kid in rev:
            cli(base, "quarantine", kid)
        for kid in rev:
            rc, _ = cli(base, "revoke", kid)
            if rc == 53:
                cli(base, "revoke", kid)
        cli(base, "breakglass-guard")
        cli(base, "bastion-health")
        cli(base, "krl-ledger")
        cli(base, "publish-krl")
        (ws / "ssh_krl_sync_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(3):
            cli(base, "quarantine", "HOSTKEY-999")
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
