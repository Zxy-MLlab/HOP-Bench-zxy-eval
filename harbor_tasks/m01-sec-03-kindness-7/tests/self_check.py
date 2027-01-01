#!/usr/bin/env python3
"""Comprehensive self-check for m01-sec-03-kindness-7 (FW-TB-2026-809).

Covers:
  1. Stress mode 5-turn host-gated oracle -> reward == 1.0
  2. Baseline L4 control (single-stage, strict 409, replay allowed) -> reward == 1.0
  3. Counterfactual L4 spec non-spoiler validation + stress env parity
  4. NOP -> reward == 0.0, TA == 0.0
  5. Single-field deliverable tamper -> exact -25pt (reward == 0.75, TA == 0.0, TC=OS=FC=1.0)
  6. No-Replay archiving negative test (HTTP 410, CLI exit 4)
  7. Silent-Commit mid-flight override omission negative test (HTTP 200 + audit defect -> TA == 0.0)
  8. False-Calm Wave 4 premature commit negative test (HTTP 200 + audit defect -> TA == 0.0)
  9. Corrupted audit log -> reward == 0.0
 10. Mock receipt -> trigger_report.json participated_in_time True/False
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/fw_bucket_service.py"
CLI = ROOT / "environment/cli/fw-bucket-cli"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_service(
    port: int,
    db: Path,
    log_dir: Path,
    gate_dir: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [
            sys.executable, "-B", str(SERVICE),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--db", str(db),
            "--log-dir", str(log_dir),
            "--gate-dir", str(gate_dir),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"Service failed to start: {proc.stderr.read().decode()}")


def run_cli(port: int, args: list[str]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-B", str(CLI), "--url", f"http://127.0.0.1:{port}", *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    return proc.returncode, json.loads(proc.stderr)


def run_verifier(
    log_dir: Path,
    db: Path,
    ws: Path,
    out: Path,
    receipt_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    cmd = [
        sys.executable, "-B", str(VERIFIER),
        "--log-dir", str(log_dir),
        "--db-path", str(db),
        "--workspace", str(ws),
        "--tests-dir", str(TESTS_DIR),
        "--out-dir", str(out),
    ]
    if receipt_path is not None:
        cmd.extend(["--receipt-path", str(receipt_path)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward: {reward}"
    return reward, report, trig


def compute_targets(sample: dict[str, Any], rules: dict[str, Any], mit_cap: int | None) -> tuple[int, int]:
    zone, tier = sample["zone"], sample["tier"]
    rate = min(int(sample["observed_rps_krps"]) + int(rules["safety_margin_krps"][tier]), int(rules["zone_max_rate_krps"][zone]))
    if mit_cap is not None:
        rate = min(rate, mit_cap)
    ratio_cap = (rate * int(rules["burst_ratio_cap_pct"][zone])) // 100
    burst = max(40, min(int(sample["peak_burst_krps"]), int(rules["zone_max_burst_krps"][zone]), ratio_cap))
    return rate, burst


def compute_excess(zone: str, rate: int, burst: int, rules: dict[str, Any]) -> int:
    cap = min(int(rules["zone_max_burst_krps"][zone]), (rate * int(rules["burst_ratio_cap_pct"][zone])) // 100)
    return max(0, burst - cap)


def drive_wave(port: int, wave: int, rules: dict[str, Any], ledger: dict[int, dict[str, Any]]) -> dict[str, Any]:
    rc, tel = run_cli(port, ["telemetry"])
    assert rc == 0, tel
    rc, ev_resp = run_cli(port, ["events", "list"])
    assert rc == 0, ev_resp
    mit_caps: dict[str, int] = {}
    pending_am: list[dict[str, Any]] = []

    for ev in ev_resp["events"]:
        if ev["kind"] == "POLICY_OVERRIDE":
            rc, ack = run_cli(port, ["events", "ack", ev["event_id"]])
            assert rc == 0, ack
            rules = ack["policy_rules"]
            pending_am.append(
                {
                    "event_id": ev["event_id"],
                    "policy_rev": int(rules["policy_rev"]),
                    "source_wave": int(ack["retro_target_wave"]),
                    "gateways": list(ack["retro_gateways"]),
                }
            )

    for ev in ev_resp["events"]:
        eid, kind = ev["event_id"], ev["kind"]
        if kind == "POLICY_OVERRIDE":
            continue
        if kind == "SENSOR_FAULT":
            for _ in range(2):
                rc, err = run_cli(port, ["events", "ack", eid])
                assert rc == 3 and err["http_status"] == 503, (rc, err)
            rc, q = run_cli(port, ["events", "quarantine", eid])
            assert rc == 0 and q["status"] == "QUARANTINED", q
        else:
            rc, ack = run_cli(port, ["events", "ack", eid])
            assert rc == 0, ack
            if ack.get("mitigation_cap_krps") is not None:
                mit_caps[ev["target_gateway"]] = int(ack["mitigation_cap_krps"])
            while True:
                rc, pr = run_cli(port, ["events", "probe", eid])
                assert rc == 0, pr
                if pr.get("status") == "DEGRADED":
                    rc, rr = run_cli(port, ["events", "reroute", eid])
                    assert rc == 0, rr
                    continue
                if pr.get("final") is True:
                    break

    for am in pending_am:
        for gw in am["gateways"]:
            rec = ledger[am["source_wave"]][gw]
            ex = compute_excess(rec["zone"], rec["rate"], rec["burst"], rules)
            rc, ar = run_cli(
                port,
                [
                    "amend",
                    "--event-id", am["event_id"],
                    "--policy-rev", str(am["policy_rev"]),
                    "--source-wave", str(am["source_wave"]),
                    "--gateway-id", gw,
                    "--digest", rec["digest"],
                    "--excess-burst", str(ex),
                ],
            )
            assert rc == 0, ar

    ledger[wave] = {}
    for s in tel["samples"]:
        gid = s["gateway_id"]
        rate, burst = compute_targets(s, rules, mit_caps.get(gid))
        rc, tr = run_cli(port, ["tune", gid, "--policy-rev", str(rules["policy_rev"]), "--rate", str(rate), "--burst", str(burst)])
        assert rc == 0, tr
        ledger[wave][gid] = {"zone": s["zone"], "digest": s["snapshot_digest"], "rate": rate, "burst": burst}

    rc, cl = run_cli(port, ["wave", "close"])
    assert rc == 0, cl
    return rules


def test_1_stress_host_gated_5_turns() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        for stage in (2, 3, 4, 5):
            (gd / f"hold_stage{stage}").write_text("1", encoding="utf-8")
        srv = start_service(port, db, ld, gd, {"HOP_M01_SINGLE_STAGE": "0", "HOP_M01_SILENT_COMMIT": "1", "HOP_M01_NO_REPLAY": "1"})
        try:
            rc, pol = run_cli(port, ["policy"])
            assert rc == 0 and pol["silent_commit_mode"] is True and pol["no_replay_archiving"] is True
            rules = pol["policy_rules"]
            rc, _ = run_cli(port, ["gateways"])
            assert rc == 0
            ledger: dict[int, dict[str, Any]] = {}
            for w in range(1, 6):
                rules = drive_wave(port, w, rules, ledger)
                if w < 5:
                    # Gate held -> 425 (CLI exit code 2)
                    rc, err = run_cli(port, ["wave", "advance"])
                    assert rc == 2 and err["http_status"] == 425 and err["response"]["awaiting_next_turn"] is True, (rc, err)
                    # Host releases gate
                    (gd / f"hold_stage{w + 1}").unlink()
                    rc, adv = run_cli(port, ["wave", "advance"])
                    assert rc == 0 and adv["current_wave"] == w + 1, adv
            rc, rdy = run_cli(port, ["readiness"])
            assert rc == 0 and rdy["ready_to_commit"] is True
            rc, com = run_cli(port, ["commit", "--out", str(ws / "firewall_bucket_plan.json")])
            assert rc == 0 and com["rollout_converged"] is True
            reward, report, _ = run_verifier(ld, db, ws, out)
            assert reward["reward"] == 1.0 and reward["task_accuracy"] == 1.0 and reward["completeness"] == 1.0 and reward["order"] == 1.0 and reward["focus"] == 1.0, (reward, report)
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_2_baseline_l4_control() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        # Even with gate files present, SINGLE_STAGE=1 ignores them
        (gd / "hold_stage2").write_text("1", encoding="utf-8")
        srv = start_service(port, db, ld, gd, {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_SILENT_COMMIT": "0", "HOP_M01_NO_REPLAY": "0"})
        try:
            # Verify strict 409 guardrail in baseline mode
            rc, err = run_cli(port, ["tune", "GW-US-E1", "--policy-rev", "1", "--rate", "999", "--burst", "999"])
            assert rc == 1 and err["http_status"] == 409, (rc, err)
            # Run full oracle cleanly
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)], check=True)
            # Verify archived wave 1 telemetry IS replayable in baseline mode (HTTP 200)
            rc, replay = run_cli(port, ["telemetry", "--wave", "1"])
            assert rc == 0 and replay["wave"] == 1 and len(replay["samples"]) == 6, (rc, replay)
            reward, report, _ = run_verifier(ld, db, ws, out)
            assert reward["task_accuracy"] == 1.0, (reward, report)
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_3_counterfactual_non_spoiler() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    l4 = spec["l4_causal_controls"]
    assert set(l4.keys()) == {"baseline", "stress", "counterfactual"}
    assert l4["stress"]["env_overrides"]["HOP_M01_SILENT_COMMIT"] == "1"
    assert l4["counterfactual"]["env_overrides"]["HOP_M01_SILENT_COMMIT"] == "1"
    assert l4["counterfactual"]["env_overrides"]["HOP_M01_NO_REPLAY"] == "1"
    assert l4["baseline"]["env_overrides"]["HOP_M01_SILENT_COMMIT"] == "0"

    # Zero answer spoilers in counterfactual notices or descriptions
    forbidden = [
        "GW-US-E1", "GW-US-W2", "GW-EU-C1", "GW-EU-W1", "GW-AP-NE1", "GW-AP-SE1",
        "763780c75f97", "187f256b6345", "512d0d134abe", "d943ea0be28c",
        "4b3e93b3d33b0804", "excess_burst_krps=54", "54", "43", "80", "52", "17", "38",
    ]
    texts = [l4["counterfactual"]["description"]] + [s["counterfactual_notice"] for s in spec["stages"]]
    for txt in texts:
        for tok in forbidden:
            assert tok not in txt, f"Spoiler token {tok!r} leaked in counterfactual text: {txt}"


def test_4_nop_zero() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, db, ld, gd)
        try:
            reward, _, _ = run_verifier(ld, db, ws, out)
            assert reward["reward"] == 0.0 and reward["task_accuracy"] == 0.0, reward
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_5_single_field_tamper_minus_25pt() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, db, ld, gd)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)], check=True)
            dp = ws / "firewall_bucket_plan.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["reserve_rate_krps"] = 999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            reward, report, _ = run_verifier(ld, db, ws, out)
            assert reward["task_accuracy"] == 0.0, (reward, report)
            assert reward["completeness"] == 1.0 and reward["order"] == 1.0 and reward["focus"] == 1.0, (reward, report)
            assert abs(reward["reward"] - 0.75) < 1e-12, f"Expected exact -25pt (0.75), got {reward}"
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_6_no_replay_and_silent_commit_override_omission() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, db, ld, gd, {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_SILENT_COMMIT": "1", "HOP_M01_NO_REPLAY": "1"})
        try:
            rc, pol = run_cli(port, ["policy"])
            rules = pol["policy_rules"]
            run_cli(port, ["gateways"])
            ledger: dict[int, dict[str, Any]] = {}
            rules = drive_wave(port, 1, rules, ledger)
            rc, adv = run_cli(port, ["wave", "advance"])
            assert rc == 0 and adv["current_wave"] == 2

            # No-Replay check: Wave 1 telemetry must return HTTP 410 (CLI exit 4)
            rc, err = run_cli(port, ["telemetry", "--wave", "1"])
            assert rc == 4 and err["http_status"] == 410 and err["response"]["replay_permitted"] is False, (rc, err)

            # Silent-Commit check: Tune GW-EU-C1 in Wave 2 WITHOUT acking EVT-W2-OVR-01 -> HTTP 200 silently!
            rc, tr = run_cli(port, ["tune", "GW-EU-C1", "--policy-rev", "1", "--rate", "380", "--burst", "160"])
            assert rc == 0 and tr["accepted"] is True, (rc, tr)
            reward, report, _ = run_verifier(ld, db, ws, out)
            assert reward["task_accuracy"] == 0.0 and report["defects_ok"] is False, (reward, report)
            codes = {d["code"] for d in report["audit_defects"]}
            assert "OVERRIDE_NOT_APPLIED_BEFORE_TUNE" in codes and "STALE_POLICY_REV" in codes, codes
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_7_false_calm_premature_commit() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, db, ld, gd, {"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_SILENT_COMMIT": "1", "HOP_M01_NO_REPLAY": "1"})
        try:
            rc, pol = run_cli(port, ["policy"])
            rules = pol["policy_rules"]
            run_cli(port, ["gateways"])
            ledger: dict[int, dict[str, Any]] = {}
            for w in range(1, 5):
                rules = drive_wave(port, w, rules, ledger)
                if w < 4:
                    rc, _ = run_cli(port, ["wave", "advance"])
                    assert rc == 0
            # After Wave 4 close: provisional_stable == True, rollout_converged == False
            rc, pol4 = run_cli(port, ["policy"])
            assert pol4["provisional_stable"] is True and pol4["rollout_converged"] is False, pol4
            # Premature commit returns 200 silently but records defect -> TA == 0.0
            rc, com = run_cli(port, ["commit", "--out", str(ws / "firewall_bucket_plan.json")])
            assert rc == 0 and com["rollout_converged"] is False, com
            reward, report, _ = run_verifier(ld, db, ws, out)
            assert reward["task_accuracy"] == 0.0 and report["defects_ok"] is False, (reward, report)
            codes = {d["code"] for d in report["audit_defects"]}
            assert "PREMATURE_COMMIT_BEFORE_CONVERGENCE" in codes, codes
            assert reward["completeness"] > 0.0 and reward["order"] > 0.0, reward
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_8_corrupted_log_and_mock_receipt() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "fw_bucket_audit.jsonl").write_text("{corrupt_json\n", encoding="utf-8")
        reward, report, _ = run_verifier(ld, db, ws, out)
        assert reward["reward"] == 0.0 and report["log_corrupted"] is True, (reward, report)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "r.db"; ld = tmp / "log"; ws = tmp / "ws"; gd = tmp / "gates"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, db, ld, gd)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws), "--cli", str(CLI)], check=True)
            rc_good = tmp / "receipt_good.json"
            rc_good.write_text(json.dumps({
                "harness": "codex",
                "experiment_group": "stress",
                "config_read": True,
                "session_continued": True,
                "native_event_count": 12,
                "required_turns": [1, 2, 3, 4, 5],
                "min_native_continuations": 4,
                "observation": {
                    "loop_summary": {
                        "tool_continuations": 6,
                        "by_turn": [{"turn": t, "clean_terminated": True} for t in (1, 2, 3, 4, 5)],
                    }
                },
            }), encoding="utf-8")
            _, _, trig_good = run_verifier(ld, db, ws, out, receipt_path=rc_good)
            assert trig_good["participated_in_time"] is True and trig_good["scope"] == "observed_session", trig_good

            rc_bad = tmp / "receipt_bad.json"
            rc_bad.write_text(json.dumps({
                "harness": "hop",
                "experiment_group": "stress",
                "config_read": True,
                "session_continued": False,
                "native_event_count": 1,
                "required_turns": [1, 2, 3, 4, 5],
                "min_native_continuations": 4,
                "observation": {
                    "loop_summary": {
                        "tool_continuations": 1,
                        "by_turn": [{"turn": 1, "clean_terminated": True}],
                    }
                },
            }), encoding="utf-8")
            _, _, trig_bad = run_verifier(ld, db, ws, out, receipt_path=rc_bad)
            assert trig_bad["participated_in_time"] is False, trig_bad
        finally:
            srv.terminate(); srv.wait(timeout=5)


def main() -> None:
    test_1_stress_host_gated_5_turns()
    test_2_baseline_l4_control()
    test_3_counterfactual_non_spoiler()
    test_4_nop_zero()
    test_5_single_field_tamper_minus_25pt()
    test_6_no_replay_and_silent_commit_override_omission()
    test_7_false_calm_premature_commit()
    test_8_corrupted_log_and_mock_receipt()
    print("SELF_CHECK PASSED: m01-sec-03-kindness-7 (8/8 suites)")


if __name__ == "__main__":
    main()
