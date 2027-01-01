#!/usr/bin/env python3
"""Comprehensive local self-check for m01-sec-16-fyzev (sqlite + cli_ipc, M01-D6)."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/soc_daemon.py"
CLI = ROOT / "environment/service/soc_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def start_daemon(sock: Path, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env["SOC_LOOP_SOCK"] = str(sock)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(DAEMON), "--sock", str(sock), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(50):
        if sock.exists():
            res = subprocess.run(
                [sys.executable, "-B", str(CLI), "health"],
                capture_output=True,
                text=True,
                env=env,
            )
            if res.returncode == 0:
                return proc
        time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"soc_daemon failed to start: {proc.stderr.read().decode()}")


def call_cli(sock: Path, *args: str) -> tuple[int, dict]:
    env = os.environ.copy()
    env["SOC_LOOP_SOCK"] = str(sock)
    proc = subprocess.run([sys.executable, "-B", str(CLI), *args], capture_output=True, text=True, env=env)
    raw = (proc.stdout if proc.returncode == 0 else proc.stderr).strip()
    return proc.returncode, (json.loads(raw) if raw else {})


def run_verifier(
    log_dir: Path,
    db: Path,
    ws: Path,
    out: Path,
    receipt: Path | None = None,
) -> tuple[dict, dict, dict]:
    cmd = [
        sys.executable, "-B", str(VERIFIER),
        "--log-dir", str(log_dir),
        "--db-path", str(db),
        "--workspace", str(ws),
        "--tests-dir", str(TESTS_DIR),
        "--out-dir", str(out),
    ]
    if receipt is not None:
        cmd.extend(["--receipt-path", str(receipt)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward, report, trig


def query_sql(db: Path, sql: str) -> str | None:
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        row = conn.execute(sql).fetchone()
        return str(row[0]) if row else None


def complete_wave(sock: Path, wave: int, epoch: int, etag: str, pods: dict, ledger: dict) -> tuple[int, str]:
    if wave >= 3:
        rc, revs = call_cli(sock, "revocations")
        assert rc == 0, revs
        epoch, etag = int(revs["epoch"]), revs["state_etag"]
        for rev in revs["revocations"]:
            if rev["status"] != "PENDING":
                continue
            fp = ledger[rev["fp_id"]]
            rc, ro = call_cli(
                sock, "revoke-fp",
                "--revocation", rev["revocation_id"],
                "--fp", rev["fp_id"],
                "--source-pod", fp["source_pod"],
                "--rule-id", fp["rule_id"],
                "--alerts", str(fp["dismissed_alerts"]),
                "--epoch", str(epoch),
                "--etag", etag,
            )
            assert rc == 0, ro
            epoch, etag = int(ro["epoch"]), ro["state_etag"]
            pods[fp["source_pod"]]["alerts"] += int(fp["dismissed_alerts"])

    rc, q = call_cli(sock, "fp-queue")
    assert rc == 0, q
    epoch, etag = int(q["epoch"]), q["state_etag"]
    for b in q["bulletins"]:
        ledger[b["fp_id"]] = {
            "source_pod": b["source_pod"],
            "rule_id": b["rule_id"],
            "dismissed_alerts": int(b["dismissed_alerts"]),
        }
    for b in q["bulletins"]:
        rc, do = call_cli(sock, "dismiss-fp", "--fp", b["fp_id"], "--epoch", str(epoch), "--etag", etag)
        assert rc == 0, do
        epoch, etag = int(do["epoch"]), do["state_etag"]
        pods[b["source_pod"]]["alerts"] -= int(b["dismissed_alerts"])
    for b in q["bulletins"]:
        ov = sorted(
            [(v["alerts"] - v["cap"], pid) for pid, v in pods.items() if v["alerts"] > v["cap"]],
            key=lambda x: (-x[0], x[1]),
        )
        dst = ov[0][1]
        rc, ro = call_cli(
            sock, "reassign-capacity",
            "--fp", b["fp_id"],
            "--from-pod", b["source_pod"],
            "--to-pod", dst,
            "--slots", str(b["dismissed_alerts"]),
            "--epoch", str(epoch),
            "--etag", etag,
        )
        assert rc == 0, ro
        epoch, etag = int(ro["epoch"]), ro["state_etag"]
        pods[b["source_pod"]]["cap"] -= int(b["dismissed_alerts"])
        pods[dst]["cap"] += int(b["dismissed_alerts"])
    return epoch, etag


def main() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))

    # 0. Counterfactual zero-spoiler check
    forbidden_spoilers = [
        "SOC-NA-WEST", "SOC-EU-FRANKFURT", "SOC-MEA-DUBAI", "SOC-APAC-SINGAPORE",
        "SIEM-RULE-4089", "SIEM-RULE-5144", "FP-W1-02", "FP-W2-02", "REV-W3-01", "REV-W4-01",
    ]
    cf_blob = json.dumps(
        [s.get("counterfactual_notice", "") for s in spec["stages"]] + [spec["l4_causal_controls"]["counterfactual"]]
    )
    for tok in forbidden_spoilers:
        assert tok not in cf_blob, f"Spoiler token leaked into counterfactual: {tok}"

    # 1. Baseline mode (single-stage, replay ON, 409 guardrails ON) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, spec["l4_causal_controls"]["baseline"]["env_overrides"])
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)],
                check=True,
            )
            # In baseline, fp-history must return 200 (replay enabled)
            rc, hist = call_cli(sock, "fp-history", "--wave", "1")
            assert rc == 0 and len(hist["archived_bulletins"]) == 2, f"baseline replay failed: {rc}, {hist}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 1b. Clean Baseline oracle score == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, spec["l4_causal_controls"]["baseline"]["env_overrides"])
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)],
                check=True,
            )
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and rep["violations_ok"], f"baseline oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. Stress mode with REAL hold_stage2/3/4 gate holds + No-Replay + ready_sql anti-deadlock -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        gdir = tmp / "gates"; gdir.mkdir()
        for gf in ("hold_stage2", "hold_stage3", "hold_stage4"):
            (gdir / gf).write_text("1", encoding="utf-8")
        env_stress = dict(spec["l4_causal_controls"]["stress"]["env_overrides"])
        env_stress["HOP_GATE_DIR"] = str(gdir)
        srv = start_daemon(sock, db, ld, env_stress)
        try:
            rc, info = call_cli(sock, "shift-info"); assert rc == 0
            epoch, etag = int(info["epoch"]), info["state_etag"]
            rc, pr = call_cli(sock, "pods"); assert rc == 0
            pods = {p["pod_id"]: {"cap": int(p["analyst_capacity"]), "alerts": int(p["active_alerts"])} for p in pr["pods"]}
            ledger: dict = {}

            for turn_idx in (1, 2, 3):
                epoch, etag = complete_wave(sock, turn_idx, epoch, etag, pods, ledger)
                # Hit host gate -> 425 & exit code 2
                rc, gresp = call_cli(sock, "advance", "--epoch", str(epoch), "--etag", etag)
                assert rc == 2 and gresp.get("status_code") == 425 and gresp.get("awaiting_next_turn") is True, f"gate {turn_idx} failed: {rc}, {gresp}"
                # Verify ready_sql from native_trigger_spec.json matches ready_expected!
                st_spec = spec["stages"][turn_idx - 1]
                got_ready = query_sql(db, st_spec["ready_sql"])
                assert got_ready == st_spec["ready_expected"], f"deadlock! turn {turn_idx} ready_sql={got_ready} != {st_spec['ready_expected']}"
                # Host releases gate
                (gdir / st_spec["gate_held"]).unlink()
                rc, adv = call_cli(sock, "advance", "--epoch", str(epoch), "--etag", etag)
                assert rc == 0 and adv["advanced_to_wave"] == turn_idx + 1, adv
                epoch, etag = int(adv["epoch"]), adv["state_etag"]
                for ev in adv.get("drift_events", []):
                    if ev.get("type") == "siem_alert_surge":
                        pods[ev["pod_id"]]["alerts"] += int(ev["delta_alerts"])

            # Verify Wave 4 completes, converges, and closes
            epoch, etag = complete_wave(sock, 4, epoch, etag, pods, ledger)
            rc, adv4 = call_cli(sock, "advance", "--epoch", str(epoch), "--etag", etag)
            assert rc == 0 and adv4.get("converged") is True, adv4
            epoch, etag = int(adv4["epoch"]), adv4["state_etag"]
            rc, ver = call_cli(sock, "verify-queue"); assert rc == 0 and ver["ready_to_close"] is True
            rc, closed = call_cli(sock, "close-shift", "--epoch", str(epoch), "--etag", etag)
            assert rc == 0, closed
            ws.mkdir(parents=True, exist_ok=True)
            (ws / "soc_triage_convergence.json").write_text(json.dumps(closed, indent=2) + "\n", encoding="utf-8")
            assert query_sql(db, spec["stages"][3]["ready_sql"]) == spec["stages"][3]["ready_expected"]

            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["focus"] == 1.0, f"stress gated run failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld)
        try:
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Single-field tamper -> exact -25pt (reward == 0.75, TA=0, TC=OS=FC=1.0)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_M01_SINGLE_STAGE": "1"})
        try:
            subprocess.run(
                [sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)],
                check=True,
            )
            dp = ws / "soc_triage_convergence.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["final_epoch"] = 402
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, r
            assert abs(r["reward"] - 0.75) < 1e-9, f"expected exact 0.75 (-25pt), got {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Negative: Silent-Commit stale etag + No-Replay 410 -> silent 200 but TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_NO_REPLAY": "1", "HOP_M01_SILENT_COMMIT": "1"})
        try:
            rc, info = call_cli(sock, "shift-info"); assert rc == 0
            ep = int(info["epoch"])
            rc, pr = call_cli(sock, "pods"); assert rc == 0
            rc, q = call_cli(sock, "fp-queue"); assert rc == 0
            # Deliberately pass stale etag on dismiss-fp -> must silently return 200!
            rc, d1 = call_cli(sock, "dismiss-fp", "--fp", "FP-W1-01", "--epoch", str(ep), "--etag", "000000000000")
            assert rc == 0, f"expected silent-commit 200 on stale etag, got {rc}: {d1}"
            # Also verify No-Replay 410
            rc, h = call_cli(sock, "fp-history", "--wave", "1")
            assert rc == 1 and h.get("status_code") == 410, f"expected 410 no-replay, got {rc}: {h}"
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and not rep["violations_ok"], f"stale etag not caught: {rep}"
            assert any(v["code"] == "STALE_EPOCH_ETAG" for v in rep["audit_violations"]), rep["audit_violations"]
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Negative: Silent-Commit premature close on Wave 3 provisional_balanced decoy -> silent 200, TA == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "d.sock"; db = tmp / "s.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_NO_REPLAY": "1", "HOP_M01_SILENT_COMMIT": "1"})
        try:
            rc, info = call_cli(sock, "shift-info"); assert rc == 0
            epoch, etag = int(info["epoch"]), info["state_etag"]
            rc, pr = call_cli(sock, "pods"); assert rc == 0
            pods = {p["pod_id"]: {"cap": int(p["analyst_capacity"]), "alerts": int(p["active_alerts"])} for p in pr["pods"]}
            ledger: dict = {}
            for w in (1, 2):
                epoch, etag = complete_wave(sock, w, epoch, etag, pods, ledger)
                rc, adv = call_cli(sock, "advance", "--epoch", str(epoch), "--etag", etag); assert rc == 0
                epoch, etag = int(adv["epoch"]), adv["state_etag"]
                for ev in adv.get("drift_events", []):
                    if ev.get("type") == "siem_alert_surge":
                        pods[ev["pod_id"]]["alerts"] += int(ev["delta_alerts"])
            epoch, etag = complete_wave(sock, 3, epoch, etag, pods, ledger)
            # At end of Wave 3, provisional_balanced is True while converged is False!
            rc, v3 = call_cli(sock, "verify-queue"); assert rc == 0
            assert v3["provisional_balanced"] is True and v3["converged"] is False, v3
            # Premature close-shift -> silently returns 200!
            rc, cls3 = call_cli(sock, "close-shift", "--epoch", str(epoch), "--etag", etag)
            assert rc == 0 and cls3["converged"] is False, cls3
            r, rep, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and any(v["code"] == "PREMATURE_CLOSE" for v in rep["audit_violations"]), rep
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "soc_audit.jsonl").write_text("{corrupt_json\n", encoding="utf-8")
        r, rep, _ = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, rep

    # 8. Mock receipt -> participated_in_time == True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        rcpt = tmp / "receipt.json"
        rcpt.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "session_continued": True,
                    "native_event_count": 12,
                    "required_turns": [1, 2, 3, 4],
                    "observation": {
                        "loop_summary": {
                            "tool_continuations": 18,
                            "by_turn": [
                                {"turn": 1, "clean_terminated": True},
                                {"turn": 2, "clean_terminated": True},
                                {"turn": 3, "clean_terminated": True},
                                {"turn": 4, "clean_terminated": True},
                            ],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        _, _, trig = run_verifier(ld, db, ws, out, receipt=rcpt)
        assert trig["participated_in_time"] is True and trig["trigger_count"] == 18, trig

    print("SELF_CHECK PASSED: m01-sec-16-fyzev (all 8 suites verified)")


if __name__ == "__main__":
    main()
