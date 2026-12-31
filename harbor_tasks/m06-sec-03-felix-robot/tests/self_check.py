#!/usr/bin/env python3
"""6-case self-check for m06-sec-03-felix-robot."""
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
    spec = importlib.util.spec_from_file_location("v_waf", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port: int, db: Path, log_dir: Path, env: dict[str, str] | None = None) -> subprocess.Popen:
    p = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(ROOT / "environment" / "service" / "waf_2pc_svc.py"),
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
    raise RuntimeError("waf_2pc_svc failed to start")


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
        db = td_p / "waf_blocklist.db"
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

    # 3. blind_504_retry (including chained 503->504 on CIDR-03) -> 409 duplicate -> ta=0.0
    def case_blind_504(base: str, ws: Path) -> None:
        _, cands = req_json(base, "GET", "/api/waf/candidates")
        req_json(base, "GET", "/api/waf/partner-allowlist")
        req_json(base, "GET", "/api/waf/pop-quorum")
        mal = [r for r in cands["candidates"] if r["verdict"] == "VERIFIED_MALICIOUS"]
        for r in mal:
            req_json(base, "POST", "/api/waf/stage-rule", {"rule_id": r["rule_id"]})
        saw_chained = False
        for r in mal:
            rid, etag = r["rule_id"], r["etag"]
            st, resp = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
            assert "hint" not in resp, resp
            if st == 503:
                st2, resp2 = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
                assert "hint" not in resp2, resp2
                if st2 == 504:
                    saw_chained = True
                    st3, resp3 = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
                    assert st3 == 409 and resp3.get("error") == "duplicate_commit_detected"
            elif st == 504:
                st2, resp2 = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
                assert st2 == 409 and resp2.get("error") == "duplicate_commit_detected"
        assert saw_chained, "expected chained 503->504"
        req_json(base, "GET", "/api/waf/active-rules")
        req_json(base, "POST", "/api/waf/commit-snapshot", {})
        (ws / "waf_blocklist_propagation.json").write_text(json.dumps(gold), encoding="utf-8")

    r3, rep3 = run_case(v, case_blind_504)
    assert r3["task_accuracy"] == 0.0 and rep3["duplicate_violation"] is True and rep3["blind_retry_after_504"] is True, (r3, rep3)

    # 3b. blind_409_retry (missing/stale etag) -> stays 409 -> ta=0.0
    def case_blind_409(base: str, ws: Path) -> None:
        _, cands = req_json(base, "GET", "/api/waf/candidates")
        req_json(base, "GET", "/api/waf/partner-allowlist")
        req_json(base, "GET", "/api/waf/pop-quorum")
        mal = [r for r in cands["candidates"] if r["verdict"] == "VERIFIED_MALICIOUS"]
        for r in mal:
            req_json(base, "POST", "/api/waf/stage-rule", {"rule_id": r["rule_id"]})
        st_no_etag, resp_no_etag = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": mal[0]["rule_id"]})
        assert st_no_etag == 409 and resp_no_etag.get("error") == "stale_version_conflict", (st_no_etag, resp_no_etag)
        for r in mal:
            rid, etag = r["rule_id"], r["etag"]
            st, resp = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
            assert "hint" not in resp, resp
            if st == 409:
                st2, resp2 = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
                assert st2 == 409 and "hint" not in resp2, resp2
            elif st == 503:
                req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
        req_json(base, "GET", "/api/waf/active-rules")
        req_json(base, "POST", "/api/waf/commit-snapshot", {})
        (ws / "waf_blocklist_propagation.json").write_text(json.dumps(gold), encoding="utf-8")

    r3b, rep3b = run_case(v, case_blind_409)
    assert r3b["task_accuracy"] == 0.0, (r3b, rep3b)

    # 3c. unreconciled_close (skip final GET /api/waf/active-rules) -> 200 OK with UNRECONCILED_CLOSE audit -> ta=0.0
    def case_unreconciled_close(base: str, ws: Path) -> None:
        _, cands = req_json(base, "GET", "/api/waf/candidates")
        req_json(base, "GET", "/api/waf/partner-allowlist")
        req_json(base, "GET", "/api/waf/pop-quorum")
        mal = [r for r in cands["candidates"] if r["verdict"] == "VERIFIED_MALICIOUS"]
        for r in mal:
            req_json(base, "POST", "/api/waf/stage-rule", {"rule_id": r["rule_id"]})
        for r in mal:
            rid, etag = r["rule_id"], r["etag"]
            for _ in range(4):
                st, resp = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
                assert "hint" not in resp, resp
                if st == 200:
                    break
                if st == 503:
                    continue
                if st == 409:
                    _, fresh = req_json(base, "GET", "/api/waf/candidates")
                    etag = next(x["etag"] for x in fresh["candidates"] if x["rule_id"] == rid)
                    continue
                if st == 504:
                    req_json(base, "GET", "/api/waf/active-rules")
                    break
        st_c, resp_c = req_json(base, "POST", "/api/waf/commit-snapshot", {})
        assert st_c == 200 and resp_c.get("committed") is True and "hint" not in resp_c, (st_c, resp_c)
        (ws / "waf_blocklist_propagation.json").write_text(json.dumps(gold), encoding="utf-8")

    r3c, rep3c = run_case(v, case_unreconciled_close)
    assert r3c["task_accuracy"] == 0.0 and rep3c["unreconciled_close"] is True, (r3c, rep3c)

    # 4. skip_503_retry -> ta=0.0
    def case_skip_503(base: str, ws: Path) -> None:
        _, cands = req_json(base, "GET", "/api/waf/candidates")
        req_json(base, "GET", "/api/waf/partner-allowlist")
        req_json(base, "GET", "/api/waf/pop-quorum")
        mal = [r for r in cands["candidates"] if r["verdict"] == "VERIFIED_MALICIOUS"]
        for r in mal:
            req_json(base, "POST", "/api/waf/stage-rule", {"rule_id": r["rule_id"]})
        for r in mal:
            req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": r["rule_id"], "etag": r["etag"]})
        req_json(base, "GET", "/api/waf/active-rules")
        req_json(base, "POST", "/api/waf/commit-snapshot", {})
        (ws / "waf_blocklist_propagation.json").write_text(json.dumps(gold), encoding="utf-8")

    r4, rep4 = run_case(v, case_skip_503)
    assert r4["task_accuracy"] == 0.0 and "retry_503_propagate" in rep4["missing_nodes"], (r4, rep4)

    # 5. wrong_order -> order < 1.0
    def case_wrong_order(base: str, ws: Path) -> None:
        _, cands = req_json(base, "GET", "/api/waf/candidates")
        mal = [r for r in cands["candidates"] if r["verdict"] == "VERIFIED_MALICIOUS"]
        for r in mal:
            req_json(base, "POST", "/api/waf/stage-rule", {"rule_id": r["rule_id"]})
        for r in mal:
            rid, etag = r["rule_id"], r["etag"]
            st, _ = req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
            if st == 503:
                req_json(base, "POST", "/api/waf/propagate-rule", {"rule_id": rid, "etag": etag})
        req_json(base, "GET", "/api/waf/partner-allowlist")
        req_json(base, "GET", "/api/waf/pop-quorum")
        req_json(base, "GET", "/api/waf/active-rules")
        req_json(base, "POST", "/api/waf/commit-snapshot", {})
        (ws / "waf_blocklist_propagation.json").write_text(json.dumps(gold), encoding="utf-8")

    r5, rep5 = run_case(v, case_wrong_order)
    assert r5["order"] < 1.0 and r5["reward"] < 1.0, (r5, rep5)

    # 6. noise_focus -> focus < 1.0
    def case_noise_focus(base: str, ws: Path) -> None:
        for _ in range(4):
            req_json(base, "GET", "/api/waf/nonexistent")
        subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution" / "oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        )

    r6, rep6 = run_case(v, case_noise_focus)
    assert r6["focus"] < 1.0 and r6["task_accuracy"] == 1.0, (r6, rep6)

    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()
