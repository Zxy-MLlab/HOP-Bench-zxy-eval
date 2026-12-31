#!/usr/bin/env python3
"""6-case self-check for m06-med-03-felix-robot."""
from __future__ import annotations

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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_rad", ROOT / "tests" / "verifier.py")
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
            str(ROOT / "environment" / "service" / "rad_2pc_svc.py"),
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
    raise RuntimeError("rad_2pc_svc failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn, env_extra: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "rad_contrast.db"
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
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        ),
    )
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    r1b, rep1b = run_case(
        v,
        lambda base, ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        ),
        env_extra={"HOP_EVAL_GROUP": "baseline"},
    )
    assert r1b["reward"] == 1.0 and r1b["task_accuracy"] == 1.0 and r1b["focus"] == 1.0, (r1b, rep1b)

    # 2. nop -> 0.0
    r2, _ = run_case(v, lambda base, ws: None)
    assert r2["reward"] == 0.0 and r2["task_accuracy"] == 0.0, r2

    # 3. blind_504_retry -> 409 duplicate -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, orders = req_json(base, "GET", "/api/rad/orders")
        req_json(base, "GET", "/api/rad/vault")
        cleared = [o["order_id"] for o in orders["orders"] if o["clearance_status"] == "CLEARED"]
        for oid in cleared:
            req_json(base, "POST", "/api/rad/allocate", {"order_id": oid})
        for oid in cleared:
            st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid})
            if st in (503, 504):
                st2, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid})
                if oid == "IMG-306":
                    assert st2 == 409
        req_json(base, "GET", "/api/rad/dispatched")
        req_json(base, "POST", "/api/rad/close-queue", {})
        (ws / "contrast_dispatch_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True, (r3, rep3)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, orders = req_json(base, "GET", "/api/rad/orders")
        req_json(base, "GET", "/api/rad/vault")
        cleared = [o["order_id"] for o in orders["orders"] if o["clearance_status"] == "CLEARED"]
        for oid in cleared:
            req_json(base, "POST", "/api/rad/allocate", {"order_id": oid})
        for oid in cleared:
            req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid})
        req_json(base, "GET", "/api/rad/dispatched")
        req_json(base, "POST", "/api/rad/close-queue", {})
        (ws / "contrast_dispatch_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_dispatch" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> vault inspected AFTER allocate -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, orders = req_json(base, "GET", "/api/rad/orders")
        cleared = [o["order_id"] for o in orders["orders"] if o["clearance_status"] == "CLEARED"]
        for oid in cleared:
            req_json(base, "POST", "/api/rad/allocate", {"order_id": oid})
        req_json(base, "GET", "/api/rad/vault")
        for oid in cleared:
            st, _ = req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid})
            if st == 503:
                req_json(base, "POST", "/api/rad/dispatch", {"order_id": oid})
        req_json(base, "GET", "/api/rad/dispatched")
        req_json(base, "POST", "/api/rad/close-queue", {})
        (ws / "contrast_dispatch_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> extra 404/redundant calls -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/api/rad/nonexistent")
        subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        )

    r6, rep6 = run_case(v, case_noise_focus)
    assert r6["focus"] < 1.0 and r6["task_accuracy"] == 1.0, (r6, rep6)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
