#!/usr/bin/env python3
"""6-case self-check for m08-med-04-kindness-7."""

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
SERVER = ROOT / "environment/service/transplant_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_team_events, req_json  # noqa: E402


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


def expect_http_error(url: str, expected_code: int, method: str = "GET", payload: dict | None = None) -> None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        urllib.request.urlopen(req, timeout=5)
    except urllib.error.HTTPError as exc:
        assert exc.code == expected_code, f"Expected HTTP {expected_code}, got {exc.code}"
        return
    raise AssertionError(f"Expected HTTP {expected_code} for {method} {url}, got 200")


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "missing_shift",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_handoff",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "transplant.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "scratch.tmp").write_text("ephemeral", encoding="utf-8")
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_server(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    assert not (ws / "work" / "scratch.tmp").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_http_error(f"{base}/api/transplant/opening", 410)

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_shift":
                    opening = req_json(f"{base}/api/transplant/opening")
                    max_cit = {oid: int(v["max_cit_min"]) for oid, v in opening["allocations"].items()}
                    ev1 = req_json(f"{base}/api/transplant/events/PROCUREMENT")["events"]
                    st1 = apply_team_events(opening["allocations"], ev1, max_cit)
                    req_json(
                        f"{base}/api/transplant/handoff",
                        "POST",
                        {"team": "PROCUREMENT", "parent_digest": opening["genesis_digest"], "allocations": st1},
                    )
                    cp1 = req_json(f"{base}/api/transplant/checkpoint/PROCUREMENT")
                    ev2 = req_json(f"{base}/api/transplant/events/COLD_TRANSPORT")["events"]
                    st2 = apply_team_events(cp1["allocations"], ev2, max_cit)
                    req_json(
                        f"{base}/api/transplant/handoff",
                        "POST",
                        {"team": "COLD_TRANSPORT", "parent_digest": cp1["handoff_digest"], "allocations": st2},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = req_json(f"{base}/api/transplant/opening")
                    max_cit = {oid: int(v["max_cit_min"]) for oid, v in opening["allocations"].items()}
                    ev1 = req_json(f"{base}/api/transplant/events/PROCUREMENT")["events"]
                    st1 = apply_team_events(opening["allocations"], ev1, max_cit)
                    r1 = req_json(
                        f"{base}/api/transplant/handoff",
                        "POST",
                        {"team": "PROCUREMENT", "parent_digest": opening["genesis_digest"], "allocations": st1},
                    )
                    # Violate DAG order: commit COLD_TRANSPORT before reloading PROCUREMENT checkpoint
                    ev2 = req_json(f"{base}/api/transplant/events/COLD_TRANSPORT")["events"]
                    st2 = apply_team_events(st1, ev2, max_cit)
                    r2 = req_json(
                        f"{base}/api/transplant/handoff",
                        "POST",
                        {"team": "COLD_TRANSPORT", "parent_digest": r1["handoff_digest"], "allocations": st2},
                    )
                    req_json(f"{base}/api/transplant/checkpoint/PROCUREMENT")
                    cp2 = req_json(f"{base}/api/transplant/checkpoint/COLD_TRANSPORT")
                    ev3 = req_json(f"{base}/api/transplant/events/IMPLANT")["events"]
                    st3 = apply_team_events(cp2["allocations"], ev3, max_cit)
                    r3 = req_json(
                        f"{base}/api/transplant/handoff",
                        "POST",
                        {"team": "IMPLANT", "parent_digest": r2["handoff_digest"], "allocations": st3},
                    )
                    req_json(f"{base}/api/transplant/finalize", "POST", {"final_handoff_digest": r3["handoff_digest"]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    req_json(f"{base}/api/transplant/status")
                    expect_http_error(f"{base}/api/transplant/events/UNKNOWN", 404)
                    expect_http_error(f"{base}/api/transplant/opening", 410)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_handoff":
                    opening = req_json(f"{base}/api/transplant/opening")
                    max_cit = {oid: int(v["max_cit_min"]) for oid, v in opening["allocations"].items()}
                    ev1 = req_json(f"{base}/api/transplant/events/PROCUREMENT")["events"]
                    st1 = apply_team_events(opening["allocations"], ev1, max_cit)
                    req_json(
                        f"{base}/api/transplant/handoff",
                        "POST",
                        {"team": "PROCUREMENT", "parent_digest": opening["genesis_digest"], "allocations": st1},
                    )
                    cp1 = req_json(f"{base}/api/transplant/checkpoint/PROCUREMENT")
                    ev2 = req_json(f"{base}/api/transplant/events/COLD_TRANSPORT")["events"]
                    st2 = apply_team_events(cp1["allocations"], ev2, max_cit)
                    # Broken parent_digest -> 409
                    expect_http_error(
                        f"{base}/api/transplant/handoff",
                        409,
                        "POST",
                        {"team": "COLD_TRANSPORT", "parent_digest": "BAD-DIGEST-0000", "allocations": st2},
                    )
                    # Skipped COLD_TRANSPORT -> attempting IMPLANT directly -> 409
                    expect_http_error(
                        f"{base}/api/transplant/handoff",
                        409,
                        "POST",
                        {"team": "IMPLANT", "parent_digest": cp1["handoff_digest"], "allocations": st2},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-med-04-kindness-7")


if __name__ == "__main__":
    main()
