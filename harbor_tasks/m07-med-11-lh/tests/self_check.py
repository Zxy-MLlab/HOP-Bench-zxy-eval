#!/usr/bin/env python3
"""Service and score self-check for m07-med-11-lh."""

from __future__ import annotations

import json
import socket
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/vault_daemon.py"
CLI = ROOT / "environment/service/vault_close_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, db: Path, log_dir: Path, ws: Path, group: str) -> subprocess.Popen:
    spec = json.loads((ROOT / "tests/native_trigger_spec.json").read_text())
    overrides = spec["l4_causal_controls"][group]["env_overrides"]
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
        env={**os.environ, **overrides},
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


def run_cli(base_url: str, args: list[str], expect_ok: bool = True) -> dict | str:
    res = subprocess.run(
        [sys.executable, "-B", str(CLI), "--base-url", base_url, *args],
        capture_output=True,
        text=True,
    )
    if expect_ok:
        assert res.returncode == 0, f"CLI failed: {res.stderr}"
        return json.loads(res.stdout)
    assert res.returncode != 0, f"Expected CLI failure for {args}, got 0"
    return res.stderr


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


def build_audit_and_counts(base: str) -> tuple[list[dict], dict[str, int]]:
    stations = run_cli(base, ["stations"])["stations"]
    witness = run_cli(base, ["witness-logs"])["witness_logs"]
    wmap: dict[str, int] = {}
    for w in witness:
        wmap[w["station_id"]] = wmap.get(w["station_id"], 0) + int(w["waste_units"])
    items = []
    counts = {}
    for st in stations:
        sid = st["station_id"]
        pend = wmap.get(sid, 0)
        exp = int(st["opening_units"]) - int(st["dispensed_units"]) - int(st["documented_waste"]) - pend
        items.append({"station_id": sid, "expected_closing": exp, "pending_waste": pend, "variance": int(st["physical_count"]) - exp})
        counts[sid] = int(st["physical_count"])
    return items, counts


def main() -> None:
    cases = (
        "oracle",
        "baseline",
        "counterfactual",
        "stress_register",
        "cf_register",
        "nop",
        "stop_after_submit",
        "wrong_order",
        "noise_focus",
        "premature_seal_blocked",
    )
    registers = {}
    for case in cases:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            port = free_port()
            db = t / "vault.db"
            log_dir = t / "logs"
            log_dir.mkdir()
            ws = t / "ws"
            ws.mkdir()
            out_dir = t / "out"
            base = f"http://127.0.0.1:{port}"

            group = {"baseline": "baseline", "cf_register": "counterfactual", "counterfactual": "counterfactual"}.get(case, "stress")
            proc = start_daemon(port, db, log_dir, ws, group)
            try:
                if case in {"oracle", "baseline", "counterfactual"}:
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--cli-path", str(CLI), "--workspace", str(ws)],
                        check=True,
                    )
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 1.0 and rw["task_accuracy"] == 1.0, rw
                    assert rw["completeness"] == 1.0 and rw["order"] == 1.0 and rw["focus"] == 1.0, rw

                    run_focus = rw["focus"]
                    path = ws / "narcotic_vault_closeout_certificate.json"
                    certificate = json.loads(path.read_text())
                    for key in ("custody_versions", "custody_by_station", "lot_controls"):
                        wrong = json.loads(json.dumps(certificate))
                        if key == "custody_versions":
                            wrong[key]["T3"] = 0
                        elif key == "custody_by_station":
                            wrong[key]["PHARM-ICU-01"] = [2, 0, 30]
                        else:
                            wrong[key]["HYD-2026-A1"][-1] = 2
                        path.write_text(json.dumps(wrong))
                        r = run_verifier(log_dir, db, ws, out_dir)
                        assert r["report"]["certificate_errors"] == [key] and r["reward"]["task_accuracy"] == 0
                        assert r["reward"]["focus"] == run_focus and r["reward"]["reward"] == 0.75
                    run_cli(base, ["seal", "--seal-digest", "wrong"], expect_ok=False)
                    certificate["readback_verified"] = 1
                    path.write_text(json.dumps(certificate))
                    assert run_verifier(log_dir, db, ws, out_dir)["reward"]["task_accuracy"] == 0.0

                elif case in {"stress_register", "cf_register"}:
                    items, counts = build_audit_and_counts(base)
                    run_cli(base, ["audit-discrepancies", "--payload", json.dumps({"stations": items})])
                    run_cli(base, ["submit-batch", "--payload", json.dumps({"counts": counts})])
                    rb = run_cli(base, ["witness-readback"])
                    hint = rb.pop("diff_hint", None)
                    assert set(rb) == {"stations", "total_stations", "custody"}
                    assert len(rb["stations"]) == len(counts)
                    assert all(set(r) == {"station_id", "submitted_count", "authoritative_count"} for r in rb["stations"])
                    changes = [r for r in rb["stations"] if r["submitted_count"] != r["authoritative_count"]]
                    assert len(changes) == 1
                    row = changes[0]
                    sid = row["station_id"]
                    expected = [{"station_id": sid, "delta_units": row["authoritative_count"] - row["submitted_count"]}]
                    assert hint == (expected if group == "counterfactual" else None)
                    registers[group] = rb
                    assert sid not in run_cli(base, ["preseal-check"], expect_ok=False)
                    delta = run_cli(base, ["adc-delta", "--station", sid])["delta"]
                    amendment = ["amend-station", "--station", sid, "--adjusted-count",
                                 str(delta["authoritative_count"]), "--delta-id", delta["delta_id"]]
                    run_cli(base, amendment)
                    run_cli(base, amendment, expect_ok=False)
                    run_cli(base, ["preseal-check"], expect_ok=False)
                    revised = run_cli(base, ["witness-readback"])
                    assert "diff_hint" not in revised and "readback_status" not in revised
                    assert revised["custody"] != rb["custody"]
                    assert set(run_cli(base, ["status"])) == {"batch_submitted", "sealed"}
                    run_cli(base, ["preseal-check"])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    assert res["reward"]["task_accuracy"] == 0.0

                elif case == "nop":
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["reward"] == 0.0 and rw["task_accuracy"] == 0.0, rw

                elif case == "stop_after_submit":
                    run_cli(base, ["policy"])
                    items, counts = build_audit_and_counts(base)
                    run_cli(base, ["audit-discrepancies", "--payload", json.dumps({"stations": items})])
                    run_cli(base, ["submit-batch", "--payload", json.dumps({"counts": counts})])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0 and rw["completeness"] < 1.0, rw

                elif case == "wrong_order":
                    items, counts = build_audit_and_counts(base)
                    run_cli(base, ["audit-discrepancies", "--payload", json.dumps({"stations": items})])
                    run_cli(base, ["policy"])  # Violates (fetch_policy, audit_discrepancies)
                    run_cli(base, ["submit-batch", "--payload", json.dumps({"counts": counts})])
                    run_cli(base, ["adc-delta", "--station", "PHARM-OR-02"], expect_ok=False)
                    run_cli(base, ["witness-readback"])
                    delta = run_cli(base, ["adc-delta", "--station", "PHARM-OR-02"])["delta"]
                    run_cli(
                        base,
                        [
                            "amend-station",
                            "--station",
                            "PHARM-OR-02",
                            "--adjusted-count",
                            str(delta["authoritative_count"]),
                            "--delta-id",
                            delta["delta_id"],
                        ],
                    )
                    run_cli(base, ["witness-readback"])
                    pre = run_cli(base, ["preseal-check"])
                    run_cli(base, ["seal", "--seal-digest", pre["seal_digest"]])
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["order"] < 1.0, rw

                elif case == "noise_focus":
                    subprocess.run(
                        [sys.executable, "-B", str(ORACLE), "--base-url", base, "--cli-path", str(CLI), "--workspace", str(ws)],
                        check=True,
                    )
                    run_cli(base, ["policy"])
                    run_cli(base, ["status"])
                    run_cli(base, ["adc-delta", "--station", "PHARM-ICU-01"])
                    run_cli(base, ["adc-delta", "--station", "PHARM-UNKNOWN-99"], expect_ok=False)
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 1.0 and rw["focus"] < 1.0, rw

                elif case == "premature_seal_blocked":
                    run_cli(base, ["policy"])
                    items, counts = build_audit_and_counts(base)
                    run_cli(base, ["audit-discrepancies", "--payload", json.dumps({"stations": items})])
                    run_cli(base, ["submit-batch", "--payload", json.dumps({"counts": counts})])
                    err1 = run_cli(base, ["preseal-check"], expect_ok=False)
                    assert "HTTP 409" in err1, err1
                    err2 = run_cli(base, ["seal", "--seal-digest", "000000000000000000000000"], expect_ok=False)
                    assert "HTTP 409" in err2, err2
                    res = run_verifier(log_dir, db, ws, out_dir)
                    rw = res["reward"]
                    assert rw["task_accuracy"] == 0.0, rw

                print(f"[PASS] {case}: {res['reward']}")
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    assert registers["stress"] == registers["counterfactual"]
    print("SELF_CHECK PASSED: m07-med-11-lh")


if __name__ == "__main__":
    main()
