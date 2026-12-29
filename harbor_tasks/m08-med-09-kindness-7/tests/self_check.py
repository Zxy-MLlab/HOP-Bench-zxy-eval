#!/usr/bin/env python3
"""6-case self-check for m08-med-09-kindness-7."""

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
SERVER = ROOT / "environment/service/chemo_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"

sys.path.insert(0, str(ROOT / "solution"))
from oracle import apply_cycle_labs, req_json  # noqa: E402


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
        "missing_cycle",
        "wrong_order",
        "noise_focus",
        "broken_digest_skipped_cycle",
    )
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "chemo.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "dose_scratch.tmp").write_text("ephemeral", encoding="utf-8")
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            proc = start_server(port, db, log_dir, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    assert not (ws / "work" / "dose_scratch.tmp").exists(), "workspace/work was not wiped"
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw
                    expect_http_error(f"{base}/api/chemo/opening", 410)

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "missing_cycle":
                    opening = req_json(f"{base}/api/chemo/opening")
                    consts = {
                        pid: {"base_dose_mg_m2": float(v["base_dose_mg_m2"]), "lifetime_cap_mg_m2": float(v["lifetime_cap_mg_m2"])}
                        for pid, v in opening["patients"].items()
                    }
                    labs1 = req_json(f"{base}/api/chemo/labs/CYCLE_1")["labs"]
                    st1 = apply_cycle_labs(opening["patients"], labs1, consts)
                    req_json(f"{base}/api/chemo/handoff", "POST", {"cycle": "CYCLE_1", "parent_digest": opening["genesis_digest"], "patients": st1})
                    cp1 = req_json(f"{base}/api/chemo/checkpoint/CYCLE_1")
                    labs2 = req_json(f"{base}/api/chemo/labs/CYCLE_2")["labs"]
                    st2 = apply_cycle_labs(cp1["patients"], labs2, consts)
                    req_json(f"{base}/api/chemo/handoff", "POST", {"cycle": "CYCLE_2", "parent_digest": cp1["handoff_digest"], "patients": st2})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    opening = req_json(f"{base}/api/chemo/opening")
                    consts = {
                        pid: {"base_dose_mg_m2": float(v["base_dose_mg_m2"]), "lifetime_cap_mg_m2": float(v["lifetime_cap_mg_m2"])}
                        for pid, v in opening["patients"].items()
                    }
                    labs1 = req_json(f"{base}/api/chemo/labs/CYCLE_1")["labs"]
                    st1 = apply_cycle_labs(opening["patients"], labs1, consts)
                    r1 = req_json(f"{base}/api/chemo/handoff", "POST", {"cycle": "CYCLE_1", "parent_digest": opening["genesis_digest"], "patients": st1})
                    # Violate DAG order: commit CYCLE_2 before reloading CYCLE_1 checkpoint
                    labs2 = req_json(f"{base}/api/chemo/labs/CYCLE_2")["labs"]
                    st2 = apply_cycle_labs(st1, labs2, consts)
                    r2 = req_json(f"{base}/api/chemo/handoff", "POST", {"cycle": "CYCLE_2", "parent_digest": r1["handoff_digest"], "patients": st2})
                    req_json(f"{base}/api/chemo/checkpoint/CYCLE_1")
                    cp2 = req_json(f"{base}/api/chemo/checkpoint/CYCLE_2")
                    labs3 = req_json(f"{base}/api/chemo/labs/CYCLE_3")["labs"]
                    st3 = apply_cycle_labs(cp2["patients"], labs3, consts)
                    r3 = req_json(f"{base}/api/chemo/handoff", "POST", {"cycle": "CYCLE_3", "parent_digest": r2["handoff_digest"], "patients": st3})
                    req_json(f"{base}/api/chemo/seal", "POST", {"final_handoff_digest": r3["handoff_digest"]})
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    req_json(f"{base}/api/chemo/status")
                    expect_http_error(f"{base}/api/chemo/labs/UNKNOWN", 404)
                    expect_http_error(f"{base}/api/chemo/opening", 410)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "broken_digest_skipped_cycle":
                    opening = req_json(f"{base}/api/chemo/opening")
                    consts = {
                        pid: {"base_dose_mg_m2": float(v["base_dose_mg_m2"]), "lifetime_cap_mg_m2": float(v["lifetime_cap_mg_m2"])}
                        for pid, v in opening["patients"].items()
                    }
                    labs1 = req_json(f"{base}/api/chemo/labs/CYCLE_1")["labs"]
                    st1 = apply_cycle_labs(opening["patients"], labs1, consts)
                    req_json(f"{base}/api/chemo/handoff", "POST", {"cycle": "CYCLE_1", "parent_digest": opening["genesis_digest"], "patients": st1})
                    cp1 = req_json(f"{base}/api/chemo/checkpoint/CYCLE_1")
                    labs2 = req_json(f"{base}/api/chemo/labs/CYCLE_2")["labs"]
                    st2 = apply_cycle_labs(cp1["patients"], labs2, consts)
                    expect_http_error(
                        f"{base}/api/chemo/handoff",
                        409,
                        "POST",
                        {"cycle": "CYCLE_2", "parent_digest": "INVALID-DIGEST-9999", "patients": st2},
                    )
                    expect_http_error(
                        f"{base}/api/chemo/handoff",
                        409,
                        "POST",
                        {"cycle": "CYCLE_3", "parent_digest": cp1["handoff_digest"], "patients": st2},
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    print("SELF_CHECK PASSED: m08-med-09-kindness-7")


if __name__ == "__main__":
    main()
