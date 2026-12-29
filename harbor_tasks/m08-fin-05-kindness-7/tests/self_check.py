#!/usr/bin/env python3
"""6-case self-check for m08-fin-05-kindness-7."""
from __future__ import annotations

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
DAEMON = ROOT / "environment/service/margin_roll_daemon.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, db: Path, log_dir: Path, ws: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(DAEMON),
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
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(proc.stderr.read().decode("utf-8", errors="replace"))


def run_verifier(log_dir: Path, db: Path, ws: Path, out_dir: Path) -> tuple[dict, dict]:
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
    rew = json.loads((out_dir / "reward.json").read_text(encoding="utf-8"))
    rep = json.loads((out_dir / "verifier_report.json").read_text(encoding="utf-8"))
    return rew, rep


def http_get(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def http_post(url: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def apply_events(balances: dict, events: list[dict]) -> dict:
    ok = {"VM_CALL_POSTED", "COLLATERAL_HAIRCUT_ADJ", "SUBSTITUTION_RELEASE"}
    out = dict(balances)
    for ev in events:
        if ev["event_type"] in ok:
            out[ev["account"]] += int(ev["delta_usd"])
    return out


def main() -> None:
    cases = [
        "oracle",
        "nop",
        "missing_shift",
        "wrong_order",
        "noise_focus",
        "broken_digest",
    ]
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "margin_roll.db"
            ld = t / "logs"
            ld.mkdir()
            ws = t / "ws"
            (ws / "work").mkdir(parents=True)
            (ws / "work" / "scratch.tmp").write_text("ephemeral", encoding="utf-8")
            out = t / "out"
            base = f"http://127.0.0.1:{port}"
            proc = start_daemon(port, db, ld, ws)
            try:
                if case == "oracle":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    assert not (ws / "work" / "scratch.tmp").exists(), "workspace/work was not wiped"
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["reward"] == 1.0 and rew["task_accuracy"] == 1.0, (rew, rep)
                    assert rew["completeness"] == 1.0 and rew["order"] == 1.0 and rew["focus"] == 1.0, rew

                elif case == "nop":
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["reward"] == 0.0 and rew["task_accuracy"] == 0.0, (rew, rep)

                elif case == "missing_shift":
                    _, op = http_get(f"{base}/opening")
                    _, a_ev = http_get(f"{base}/session/ASIA")
                    a_bal = apply_events(op["opening_margin_usd"], a_ev["events"])
                    st, _ = http_post(f"{base}/handoff", {"margin_usd": a_bal})
                    assert st == 200
                    # Verify /opening is locked after ASIA handoff
                    lock_st, _ = http_get(f"{base}/opening")
                    assert lock_st == 403, f"expected 403 on locked /opening, got {lock_st}"
                    _, a_cp = http_get(f"{base}/checkpoint/ASIA")
                    _, l_ev = http_get(f"{base}/session/LONDON")
                    l_bal = apply_events(a_cp["margin_usd"], l_ev["events"])
                    st, _ = http_post(f"{base}/handoff", {"margin_usd": l_bal, "parent_digest": a_cp["digest"]})
                    assert st == 200
                    # Skip NY and finalize
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["task_accuracy"] == 0.0 and rew["completeness"] < 1.0 and rew["order"] < 1.0, (rew, rep)

                elif case == "wrong_order":
                    # Complete ASIA, then hand off LONDON using digest from handoff response BEFORE reloading /checkpoint/ASIA,
                    # then call /checkpoint/ASIA afterwards -> violates edge (resume_london_checkpoint -> handoff_london)
                    _, op = http_get(f"{base}/opening")
                    _, a_ev = http_get(f"{base}/session/ASIA")
                    a_bal = apply_events(op["opening_margin_usd"], a_ev["events"])
                    _, a_ho = http_post(f"{base}/handoff", {"margin_usd": a_bal})
                    _, l_ev = http_get(f"{base}/session/LONDON")
                    l_bal = apply_events(a_bal, l_ev["events"])
                    st, l_ho = http_post(f"{base}/handoff", {"margin_usd": l_bal, "parent_digest": a_ho["digest"]})
                    assert st == 200
                    # Late checkpoint reload for ASIA
                    http_get(f"{base}/checkpoint/ASIA")
                    _, l_cp = http_get(f"{base}/checkpoint/LONDON")
                    _, n_ev = http_get(f"{base}/session/NY")
                    n_bal = apply_events(l_cp["margin_usd"], n_ev["events"])
                    _, n_ho = http_post(f"{base}/handoff", {"margin_usd": n_bal, "parent_digest": l_cp["digest"]})
                    http_post(f"{base}/finalize", {"final_digest": n_ho["digest"]})
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["completeness"] == 1.0 and rew["order"] < 1.0, (rew, rep)

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--workspace", str(ws)],
                        check=True,
                    )
                    # Add noisy/invalid calls
                    http_get(f"{base}/opening")
                    http_get(f"{base}/nonexistent")
                    http_get(f"{base}/session/ASIA")
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["task_accuracy"] == 1.0 and rew["focus"] < 1.0 and rew["reward"] < 1.0, (rew, rep)

                elif case == "broken_digest":
                    _, op = http_get(f"{base}/opening")
                    _, a_ev = http_get(f"{base}/session/ASIA")
                    a_bal = apply_events(op["opening_margin_usd"], a_ev["events"])
                    st, _ = http_post(f"{base}/handoff", {"margin_usd": a_bal})
                    assert st == 200
                    _, a_cp = http_get(f"{base}/checkpoint/ASIA")
                    _, l_ev = http_get(f"{base}/session/LONDON")
                    l_bal = apply_events(a_cp["margin_usd"], l_ev["events"])
                    # Wrong parent_digest must be rejected with 403
                    bad_st, _ = http_post(f"{base}/handoff", {"margin_usd": l_bal, "parent_digest": "0000000000000000"})
                    assert bad_st == 403, f"expected 403 for wrong parent_digest, got {bad_st}"
                    # Skipped handoff finalize must be rejected with 409
                    skip_st, _ = http_post(f"{base}/finalize", {"final_digest": a_cp["digest"]})
                    assert skip_st == 409, f"expected 409 for premature finalize, got {skip_st}"
                    rew, rep = run_verifier(ld, db, ws, out)
                    assert rew["task_accuracy"] == 0.0, (rew, rep)

            finally:
                proc.terminate()
                proc.wait(timeout=5)
    print("SELF_CHECK PASSED: m08-fin-05-kindness-7")


if __name__ == "__main__":
    main()
