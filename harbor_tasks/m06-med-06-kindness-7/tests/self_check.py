#!/usr/bin/env python3
"""6-case self-check for m06-med-06-kindness-7."""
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

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "environment" / "bin" / "kit-2pc"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_kit", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "kit_2pc_svc.py"),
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
    raise RuntimeError("kit_2pc_svc failed to start")


def cli_call(base: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ)
    env["KIT_2PC_URL"] = base
    p = subprocess.run([sys.executable, "-B", str(CLI), *args], env=env, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


def run_case(v, fn):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "kit_release.db"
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
                "--cli-path",
                str(CLI),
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

    # 3. blind_504_retry -> exit 49 / HTTP 409 -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, inv = cli_call(base, "list-kits")
        cli_call(base, "autoclave-status")
        sterile = [k["kit_id"] for k in inv["kits"] if k["sterility_state"] == "STERILE_PASS"]
        for kid in sterile:
            cli_call(base, "reserve-tray", kid)
        for kid in sterile:
            rc, _ = cli_call(base, "release-kit", kid)
            if rc in (53, 54):
                rc2, _ = cli_call(base, "release-kit", kid)
                if kid == "KIT-606":
                    assert rc2 == 49
        cli_call(base, "release-ledger")
        cli_call(base, "seal-manifest")
        (ws / "sterile_kit_release.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True, (r3, rep3)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, inv = cli_call(base, "list-kits")
        cli_call(base, "autoclave-status")
        sterile = [k["kit_id"] for k in inv["kits"] if k["sterility_state"] == "STERILE_PASS"]
        for kid in sterile:
            cli_call(base, "reserve-tray", kid)
        for kid in sterile:
            cli_call(base, "release-kit", kid)
        cli_call(base, "release-ledger")
        cli_call(base, "seal-manifest")
        (ws / "sterile_kit_release.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_release" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> autoclave-status called AFTER reserve-tray -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, inv = cli_call(base, "list-kits")
        sterile = [k["kit_id"] for k in inv["kits"] if k["sterility_state"] == "STERILE_PASS"]
        for kid in sterile:
            cli_call(base, "reserve-tray", kid)
        cli_call(base, "autoclave-status")
        for kid in sterile:
            rc, _ = cli_call(base, "release-kit", kid)
            if rc == 53:
                cli_call(base, "release-kit", kid)
        cli_call(base, "release-ledger")
        cli_call(base, "seal-manifest")
        (ws / "sterile_kit_release.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> extra redundant calls -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(3):
            cli_call(base, "autoclave-status")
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
