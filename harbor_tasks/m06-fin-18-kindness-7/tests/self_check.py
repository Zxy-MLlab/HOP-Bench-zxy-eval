#!/usr/bin/env python3
"""6-case self-check for m06-fin-18-kindness-7."""
from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_lc", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "lc_2pc_svc.py"),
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
    raise RuntimeError("lc_2pc_svc failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "lc_settlement.db"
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
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        ),
    )
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 2. nop -> 0.0
    r2, _ = run_case(v, lambda base, ws: None)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. blind_504_retry -> 409 duplicate -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        req_json(base, "GET", "/api/lc/credit-line")
        comp = [d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT"]
        for did in comp:
            req_json(base, "POST", "/api/lc/stage", {"draft_id": did})
        for did in comp:
            st, _ = req_json(base, "POST", "/api/lc/settle", {"draft_id": did})
            if st in (503, 504):
                st2, _ = req_json(base, "POST", "/api/lc/settle", {"draft_id": did})
                if did == "LC-4106":
                    assert st2 == 409
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True, (r3, rep3)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        req_json(base, "GET", "/api/lc/credit-line")
        comp = [d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT"]
        for did in comp:
            req_json(base, "POST", "/api/lc/stage", {"draft_id": did})
        for did in comp:
            req_json(base, "POST", "/api/lc/settle", {"draft_id": did})
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_settle" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, drafts = req_json(base, "GET", "/api/lc/drafts")
        comp = [d["draft_id"] for d in drafts["drafts"] if d["compliance_status"] == "COMPLIANT"]
        for did in comp:
            req_json(base, "POST", "/api/lc/stage", {"draft_id": did})
        for did in comp:
            st, _ = req_json(base, "POST", "/api/lc/settle", {"draft_id": did})
            if st == 503:
                req_json(base, "POST", "/api/lc/settle", {"draft_id": did})
        req_json(base, "GET", "/api/lc/credit-line")
        req_json(base, "GET", "/api/lc/settled-ledger")
        req_json(base, "POST", "/api/lc/seal-batch", {})
        (ws / "lc_drawdown_settlement.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/api/lc/unknown-endpoint")
        subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        )

    r6, rep6 = run_case(v, case_noise_focus)
    assert r6["focus"] < 1.0 and r6["task_accuracy"] == 1.0, (r6, rep6)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
