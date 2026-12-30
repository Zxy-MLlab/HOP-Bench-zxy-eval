#!/usr/bin/env python3
"""6-case self-check for m08-med-19-realxuzijun."""

import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "environment/service/path_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_station_events, http_json  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int, db: Path, log_dir: Path, ws: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(SERVER),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            str(db),
            "--log-dir",
            str(log_dir),
            "--workspace",
            str(ws),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(proc.stderr.read().decode("utf-8", errors="replace"))


def run_verifier(log_dir: Path, db: Path, ws: Path, out_dir: Path) -> dict:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(VERIFIER),
            "--hop-log-dir",
            str(log_dir),
            "--db-path",
            str(db),
            "--workspace",
            str(ws),
            "--tests-dir",
            str(ROOT / "tests"),
            "--out-dir",
            str(out_dir),
        ],
        check=True,
    )
    reward = json.loads((out_dir / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out_dir / "verifier_report.json").read_text(encoding="utf-8"))
    rtxt = (out_dir / "reward.txt").read_text(encoding="utf-8").strip()
    assert str(reward["reward"]) == rtxt, (reward, rtxt)
    assert set(reward.keys()) == {"reward", "task_accuracy", "completeness", "order", "focus"}, reward
    return {"reward": reward, "report": report}


def expect_http_error(base_url: str, path: str, expected_code: int, method: str = "GET", payload: dict | None = None) -> None:
    try:
        http_json(base_url, path, method=method, payload=payload)
    except urllib.error.HTTPError as exc:
        assert exc.code == expected_code, f"Expected HTTP {expected_code} for {path}, got {exc.code}"
        return
    raise AssertionError(f"Expected HTTP {expected_code} for {path}, got 200")


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "missing_station",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_transfer",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "path_chain.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "bench_scratch.tmp").write_text("ephemeral", encoding="utf-8")
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_server(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(ORACLE),
                            "--base-url",
                            base,
                            "--workspace",
                            str(ws),
                        ],
                        check=True,
                    )
                    assert not (ws / "work" / "bench_scratch.tmp").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_http_error(base, "/api/path/opening", 403)

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_station":
                    http_json(base, "/api/path/status")
                    opening = http_json(base, "/api/path/opening")
                    g_ev = http_json(base, "/api/path/events/GROSSING")["events"]
                    g_st = apply_station_events(opening["cassettes"], g_ev)
                    http_json(
                        base,
                        "/api/path/transfer",
                        method="POST",
                        payload={"station": "GROSSING", "parent_digest": opening["genesis_digest"], "cassettes": g_st},
                    )
                    g_cp = http_json(base, "/api/path/custody/GROSSING")
                    e_ev = http_json(base, "/api/path/events/EMBEDDING")["events"]
                    e_st = apply_station_events(g_cp["cassettes"], e_ev)
                    http_json(
                        base,
                        "/api/path/transfer",
                        method="POST",
                        payload={"station": "EMBEDDING", "parent_digest": g_cp["transfer_digest"], "cassettes": e_st},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    # Violate DAG order: load opening BEFORE status, and commit EMBEDDING before reloading GROSSING custody
                    opening = http_json(base, "/api/path/opening")
                    http_json(base, "/api/path/status")
                    g_ev = http_json(base, "/api/path/events/GROSSING")["events"]
                    g_st = apply_station_events(opening["cassettes"], g_ev)
                    g_res = http_json(
                        base,
                        "/api/path/transfer",
                        method="POST",
                        payload={"station": "GROSSING", "parent_digest": opening["genesis_digest"], "cassettes": g_st},
                    )
                    e_ev = http_json(base, "/api/path/events/EMBEDDING")["events"]
                    e_st = apply_station_events(g_st, e_ev)
                    e_res = http_json(
                        base,
                        "/api/path/transfer",
                        method="POST",
                        payload={"station": "EMBEDDING", "parent_digest": g_res["transfer_digest"], "cassettes": e_st},
                    )
                    http_json(base, "/api/path/custody/GROSSING")
                    e_cp = http_json(base, "/api/path/custody/EMBEDDING")
                    m_ev = http_json(base, "/api/path/events/MICROSCOPY")["events"]
                    m_st = apply_station_events(e_cp["cassettes"], m_ev)
                    m_res = http_json(
                        base,
                        "/api/path/transfer",
                        method="POST",
                        payload={"station": "MICROSCOPY", "parent_digest": e_res["transfer_digest"], "cassettes": m_st},
                    )
                    http_json(base, "/api/path/signout", method="POST", payload={"final_digest": m_res["transfer_digest"]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(ORACLE),
                            "--base-url",
                            base,
                            "--workspace",
                            str(ws),
                        ],
                        check=True,
                    )
                    http_json(base, "/api/path/status")
                    expect_http_error(base, "/api/path/opening", 403)
                    expect_http_error(base, "/api/path/events/INVALID", 404)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_transfer":
                    http_json(base, "/api/path/status")
                    opening = http_json(base, "/api/path/opening")
                    g_ev = http_json(base, "/api/path/events/GROSSING")["events"]
                    g_st = apply_station_events(opening["cassettes"], g_ev)
                    http_json(
                        base,
                        "/api/path/transfer",
                        method="POST",
                        payload={"station": "GROSSING", "parent_digest": opening["genesis_digest"], "cassettes": g_st},
                    )
                    g_cp = http_json(base, "/api/path/custody/GROSSING")
                    e_ev = http_json(base, "/api/path/events/EMBEDDING")["events"]
                    e_st = apply_station_events(g_cp["cassettes"], e_ev)
                    # Broken parent_digest -> HTTP 409
                    expect_http_error(
                        base,
                        "/api/path/transfer",
                        409,
                        method="POST",
                        payload={"station": "EMBEDDING", "parent_digest": "BROKEN-DIGEST-9999", "cassettes": e_st},
                    )
                    # Skipped EMBEDDING -> attempting MICROSCOPY directly -> HTTP 409
                    expect_http_error(
                        base,
                        "/api/path/transfer",
                        409,
                        method="POST",
                        payload={"station": "MICROSCOPY", "parent_digest": g_cp["transfer_digest"], "cassettes": e_st},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-med-19-realxuzijun")


if __name__ == "__main__":
    main()
