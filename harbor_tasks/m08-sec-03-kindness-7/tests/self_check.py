#!/usr/bin/env python3
"""6-case self-check for m08-sec-03-kindness-7."""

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
SERVER = ROOT / "environment/service/wave_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_wave_directives, http_json  # noqa: E402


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
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError(f"Expected HTTP {expected_code} for {method} {path}, got 200")
    except urllib.error.HTTPError as exc:
        assert exc.code == expected_code, f"Expected HTTP {expected_code}, got {exc.code}"


def main() -> None:
    cases = (
        "oracle",
        "nop",
        "missing_wave",
        "wrong_order",
        "noise_focus",
        "broken_digest_and_skipped_wave",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "ransom_wave.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "scratch_iocs.txt").write_text("ephemeral-ioc-cache", encoding="utf-8")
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
                    assert not (ws / "work" / "scratch_iocs.txt").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_http_error(base, "/api/wave/opening", 403)

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_wave":
                    opening = http_json(base, "/api/wave/opening")
                    d1 = http_json(base, "/api/wave/directives/ISOLATE")["directives"]
                    s1 = apply_wave_directives(opening["subnets"], d1)
                    http_json(
                        base,
                        "/api/wave/rollover",
                        method="POST",
                        payload={"wave": "ISOLATE", "parent_digest": opening["genesis_digest"], "subnets": s1},
                    )
                    cp1 = http_json(base, "/api/wave/checkpoint/ISOLATE")
                    d2 = http_json(base, "/api/wave/directives/ERADICATE")["directives"]
                    s2 = apply_wave_directives(cp1["subnets"], d2)
                    http_json(
                        base,
                        "/api/wave/rollover",
                        method="POST",
                        payload={"wave": "ERADICATE", "parent_digest": cp1["rollover_digest"], "subnets": s2},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = http_json(base, "/api/wave/opening")
                    d1 = http_json(base, "/api/wave/directives/ISOLATE")["directives"]
                    s1 = apply_wave_directives(opening["subnets"], d1)
                    r1 = http_json(
                        base,
                        "/api/wave/rollover",
                        method="POST",
                        payload={"wave": "ISOLATE", "parent_digest": opening["genesis_digest"], "subnets": s1},
                    )
                    # Violate DAG order: commit ERADICATE before reloading ISOLATE checkpoint
                    d2 = http_json(base, "/api/wave/directives/ERADICATE")["directives"]
                    s2 = apply_wave_directives(s1, d2)
                    r2 = http_json(
                        base,
                        "/api/wave/rollover",
                        method="POST",
                        payload={"wave": "ERADICATE", "parent_digest": r1["rollover_digest"], "subnets": s2},
                    )
                    http_json(base, "/api/wave/checkpoint/ISOLATE")
                    cp2 = http_json(base, "/api/wave/checkpoint/ERADICATE")
                    d3 = http_json(base, "/api/wave/directives/RECOVER")["directives"]
                    s3 = apply_wave_directives(cp2["subnets"], d3)
                    r3 = http_json(
                        base,
                        "/api/wave/rollover",
                        method="POST",
                        payload={"wave": "RECOVER", "parent_digest": r2["rollover_digest"], "subnets": s3},
                    )
                    http_json(base, "/api/wave/checkpoint/RECOVER")
                    http_json(base, "/api/wave/seal", method="POST", payload={"final_digest": r3["rollover_digest"]})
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
                    http_json(base, "/api/wave/status")
                    expect_http_error(base, "/api/wave/opening", 403)
                    expect_http_error(base, "/api/wave/directives/UNKNOWN", 404)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_and_skipped_wave":
                    opening = http_json(base, "/api/wave/opening")
                    d1 = http_json(base, "/api/wave/directives/ISOLATE")["directives"]
                    s1 = apply_wave_directives(opening["subnets"], d1)
                    http_json(
                        base,
                        "/api/wave/rollover",
                        method="POST",
                        payload={"wave": "ISOLATE", "parent_digest": opening["genesis_digest"], "subnets": s1},
                    )
                    cp1 = http_json(base, "/api/wave/checkpoint/ISOLATE")
                    d2 = http_json(base, "/api/wave/directives/ERADICATE")["directives"]
                    s2 = apply_wave_directives(cp1["subnets"], d2)
                    # Wrong parent_digest -> HTTP 409
                    expect_http_error(
                        base,
                        "/api/wave/rollover",
                        409,
                        method="POST",
                        payload={"wave": "ERADICATE", "parent_digest": "WRONG-DIGEST-0000", "subnets": s2},
                    )
                    # Skipped ERADICATE -> attempting RECOVER directly -> HTTP 409
                    expect_http_error(
                        base,
                        "/api/wave/rollover",
                        409,
                        method="POST",
                        payload={"wave": "RECOVER", "parent_digest": cp1["rollover_digest"], "subnets": s2},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-sec-03-kindness-7")


if __name__ == "__main__":
    main()
