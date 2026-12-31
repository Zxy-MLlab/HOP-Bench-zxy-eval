#!/usr/bin/env python3
"""6-case self-check for m06-med-16-kindness-7."""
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

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v_rand", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str] | None = None) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "rand_2pc_svc.py"),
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
    raise RuntimeError("rand_2pc_svc failed to start")


def req_json(base: str, method: str, path: str, body=None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_case(v, fn, baseline: bool = False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_p = Path(td)
        ws = td_p / "ws"
        ws.mkdir()
        db = td_p / "rand_shipment.db"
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
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        ),
        baseline=False,
    )
    assert r1["reward"] == 1.0 and r1["task_accuracy"] == 1.0 and r1["focus"] == 1.0, (r1, rep1)

    # 1b. oracle (baseline) -> 1.0
    r1b, rep1b = run_case(
        v,
        lambda base, ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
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
        _, sites = req_json(base, "GET", "/api/rand/sites")
        req_json(base, "GET", "/api/rand/depot-stock")
        req_json(base, "GET", "/api/rand/cold-chain-policy")
        active = [s for s in sites["sites"] if s["irb_status"] == "ACTIVE"]
        for s in active:
            req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        for s in active:
            sid, etag = s["site_id"], s["etag"]
            st, resp = req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            if st in (503, 504):
                st2, dup_resp = req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
                if st == 504:
                    assert st2 == 409 and dup_resp.get("error") == "duplicate_commit_detected"
            elif st == 409 and resp.get("error") == "stale_version_conflict":
                _, fresh = req_json(base, "GET", "/api/rand/sites")
                fresh_etag = next(x["etag"] for x in fresh["sites"] if x["site_id"] == sid)
                req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": fresh_etag})
        req_json(base, "GET", "/api/rand/shipment-ledger")
        req_json(base, "POST", "/api/rand/finalize-wave", {})
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True and rep3["blind_retry_after_504"] is True, (r3, rep3)

    # 3b. blind_409_retry (missing/stale etag) -> stays 409 -> ta=0.0
    def case_blind_409(base: str, ws: Path) -> None:
        _, sites = req_json(base, "GET", "/api/rand/sites")
        req_json(base, "GET", "/api/rand/depot-stock")
        req_json(base, "GET", "/api/rand/cold-chain-policy")
        active = [s for s in sites["sites"] if s["irb_status"] == "ACTIVE"]
        for s in active:
            req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        # Missing etag on any item must return 409 stale_version_conflict
        st_no_etag, resp_no_etag = req_json(base, "POST", "/api/rand/ship", {"site_id": active[0]["site_id"]})
        assert st_no_etag == 409 and resp_no_etag.get("error") == "stale_version_conflict", (st_no_etag, resp_no_etag)
        for s in active:
            sid, etag = s["site_id"], s["etag"]
            st, _ = req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            if st == 409:
                st2, _ = req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
                assert st2 == 409
            elif st == 503:
                req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
        req_json(base, "GET", "/api/rand/shipment-ledger")
        req_json(base, "POST", "/api/rand/finalize-wave", {})
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3b, rep3b = run_case(v, case_blind_409)
    assert r3b["task_accuracy"] == 0.0, (r3b, rep3b)

    # 3c. skip_post_recovery_reconcile -> 200 OK with UNRECONCILED_CLOSE audit -> ta=0.0
    def case_unreconciled_close(base: str, ws: Path) -> None:
        _, sites = req_json(base, "GET", "/api/rand/sites")
        req_json(base, "GET", "/api/rand/depot-stock")
        req_json(base, "GET", "/api/rand/cold-chain-policy")
        active = [s for s in sites["sites"] if s["irb_status"] == "ACTIVE"]
        for s in active:
            req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        for s in active:
            sid, etag = s["site_id"], s["etag"]
            st, resp = req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            if st == 503:
                req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            elif st == 504:
                req_json(base, "GET", "/api/rand/shipment-ledger")
            elif st == 409 and resp.get("error") == "stale_version_conflict":
                _, fresh = req_json(base, "GET", "/api/rand/sites")
                fresh_etag = next(x["etag"] for x in fresh["sites"] if x["site_id"] == sid)
                req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": fresh_etag})
        st_fin, fin_resp = req_json(base, "POST", "/api/rand/finalize-wave", {})
        assert st_fin == 200 and fin_resp.get("finalized") is True and "hint" not in fin_resp, fin_resp
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r3c, rep3c = run_case(v, case_unreconciled_close)
    assert r3c["task_accuracy"] == 0.0 and rep3c["unreconciled_close"] is True, (r3c, rep3c)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, sites = req_json(base, "GET", "/api/rand/sites")
        req_json(base, "GET", "/api/rand/depot-stock")
        req_json(base, "GET", "/api/rand/cold-chain-policy")
        active = [s for s in sites["sites"] if s["irb_status"] == "ACTIVE"]
        for s in active:
            req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        for s in active:
            req_json(base, "POST", "/api/rand/ship", {"site_id": s["site_id"], "etag": s["etag"]})
        req_json(base, "GET", "/api/rand/shipment-ledger")
        req_json(base, "POST", "/api/rand/finalize-wave", {})
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_ship" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, sites = req_json(base, "GET", "/api/rand/sites")
        active = [s for s in sites["sites"] if s["irb_status"] == "ACTIVE"]
        for s in active:
            req_json(base, "POST", "/api/rand/reserve", {"site_id": s["site_id"]})
        for s in active:
            sid, etag = s["site_id"], s["etag"]
            st, resp = req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            if st == 503:
                req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": etag})
            elif st == 409 and resp.get("error") == "stale_version_conflict":
                _, fresh = req_json(base, "GET", "/api/rand/sites")
                fresh_etag = next(x["etag"] for x in fresh["sites"] if x["site_id"] == sid)
                req_json(base, "POST", "/api/rand/ship", {"site_id": sid, "etag": fresh_etag})
        req_json(base, "GET", "/api/rand/depot-stock")
        req_json(base, "GET", "/api/rand/cold-chain-policy")
        req_json(base, "GET", "/api/rand/shipment-ledger")
        req_json(base, "POST", "/api/rand/finalize-wave", {})
        (ws / "rand_kit_shipment_report.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/api/rand/unknown-route")
        subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        )

    r6, rep6 = run_case(v, case_noise_focus)
    assert r6["focus"] < 1.0 and r6["task_accuracy"] == 1.0, (r6, rep6)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
