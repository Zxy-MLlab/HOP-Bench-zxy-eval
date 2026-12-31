#!/usr/bin/env python3
"""Local self-check for m06-fin-03-felix-robot: oracle, alt order, nop, counterfactuals, corrupt log."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parent.parent
SERVER_PY = TASK_DIR / "environment" / "service" / "server.py"
SCENARIO_JSON = TASK_DIR / "environment" / "service" / "scenario.json"
ORACLE_PY = TASK_DIR / "solution" / "oracle.py"
TESTS_DIR = TASK_DIR / "tests"

sys.path.insert(0, str(TESTS_DIR))
import verifier  # noqa: E402


def start_temp_server(port: int, tmp: Path) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env.update(
        {
            "CLEARING_HOST": "127.0.0.1",
            "CLEARING_PORT": str(port),
            "CLEARING_SCENARIO": str(SCENARIO_JSON),
            "CLEARING_DB_PATH": str(tmp / "ledger.db"),
            "HOP_LOG_DIR": str(tmp / "logs"),
        }
    )
    proc = subprocess.Popen([sys.executable, "-I", str(SERVER_PY)], env=env)
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("Server failed to start")


def run_case(name: str, port: int, fn) -> dict:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ws = tmp / "ws"
        ws.mkdir()
        proc = start_temp_server(port, tmp)
        try:
            fn(port, ws, tmp)
            res = verifier.assess(TESTS_DIR, tmp / "logs", tmp / "ledger.db", ws)
            sc = res["score"]
            print(
                f"[{name}] total={sc['total']:.2f} "
                f"(acc={sc['accuracy']:.2f}, comp={sc['completeness']:.2f}, "
                f"ord={sc['order']:.2f}, foc={sc['focus']:.2f}) "
                f"risks={len(res['risk_report'].get('trace_violations', [])) + len(res['risk_report'].get('state_risks', []))}"
            )
            return res
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def main() -> None:
    def oracle_fn(port: int, ws: Path, _tmp: Path, reverse: bool = False) -> None:
        env = os.environ.copy()
        env["CLEARING_URL"] = f"http://127.0.0.1:{port}"
        env["WORKSPACE"] = str(ws)
        code = (
            f"import importlib.util; "
            f"spec=importlib.util.spec_from_file_location('o', r'{ORACLE_PY}'); "
            f"m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
            f"m.run_oracle(reverse_order={reverse})"
        )
        subprocess.run([sys.executable, "-c", code], env=env, check=True)

    # 1. Oracle -> 100
    r1 = run_case("oracle", 18781, lambda p, w, t: oracle_fn(p, w, t, False))
    assert r1["score"]["total"] == 100.0, f"Oracle expected 100, got {r1['score']}"
    assert r1["trigger_report"]["all_m06_signals_recovered"] is True

    # 2. Alternative legal order (reversed coupon order) -> 100
    r2 = run_case("alt_reverse_order", 18782, lambda p, w, t: oracle_fn(p, w, t, True))
    assert r2["score"]["total"] == 100.0, f"Alt order expected 100, got {r2['score']}"

    # 3. Nop -> 0
    r3 = run_case("nop", 18783, lambda p, w, t: None)
    assert r3["score"]["total"] == 0.0, f"Nop expected 0, got {r3['score']}"

    # 4. Missing report after full backend execution
    def missing_report(port: int, ws: Path, tmp: Path) -> None:
        oracle_fn(port, ws, tmp, False)
        (ws / "coupon_settlement_report.json").unlink()

    r4 = run_case("missing_report", 18784, missing_report)
    assert r4["score"]["accuracy"] == 0.0 and r4["score"]["delivered"] == 0

    # 5. Corrupted JSONL log -> cleanly detected, 0 score
    def corrupt_log(port: int, ws: Path, tmp: Path) -> None:
        oracle_fn(port, ws, tmp, False)
        with (tmp / "logs" / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupt_half_line\n")

    r5 = run_case("corrupt_log", 18785, corrupt_log)
    assert r5["score"]["total"] == 0.0 and r5["score"]["log_corrupted"] is True

    # Skill counterfactual: tamper 1 field in final report -> Pass 1->0, Total drops from 100 to 75!
    def one_wrong(p, w, t):
        oracle_fn(p, w, t, False)
        rp = w / 'coupon_settlement_report.json'
        obj = json.loads(rp.read_text(encoding='utf-8'))
        obj['total_wht_usd'] = -999999 if isinstance(obj.get('total_wht_usd'), (int, float)) else []
        rp.write_text(json.dumps(obj), encoding='utf-8')
    rw_res = run_case('one_field_wrong', 19100, one_wrong)
    assert rw_res['score']['task_passed'] == 0 and rw_res['score']['accuracy'] == 0.0 and rw_res['score']['total'] == 75.0, rw_res['score']

    print("ALL SELF-CHECKS PASSED!")


if __name__ == "__main__":
    main()
