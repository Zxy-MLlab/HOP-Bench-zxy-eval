#!/usr/bin/env python3
"""Comprehensive self-check for m01-sec-19-ricardoyang210-glitch."""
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
DAEMON = ROOT / "environment/service/dep_socketd.py"
CLI = ROOT / "environment/cli/dep-wave"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def start_daemon(sock: Path, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(DAEMON), "--socket", str(sock), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(50):
        if sock.exists():
            res = subprocess.run([sys.executable, "-B", str(CLI), "--sock", str(sock), "health"], capture_output=True, text=True)
            if res.returncode == 0:
                return proc
        time.sleep(0.08)
    proc.kill()
    raise RuntimeError(f"dep_socketd failed: {proc.stderr.read().decode()}")


def cli_run(sock: Path, args: list[str], expect_rc: int | None = 0) -> tuple[int, dict]:
    res = subprocess.run([sys.executable, "-B", str(CLI), "--sock", str(sock), *args], capture_output=True, text=True)
    if expect_rc is not None and res.returncode != expect_rc:
        raise AssertionError(f"CLI {args} rc={res.returncode} expected={expect_rc} out={res.stdout} err={res.stderr}")
    raw = res.stdout if res.returncode == 0 else res.stderr
    return res.returncode, json.loads(raw)


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path, receipt: Path | None = None) -> tuple[dict, dict, dict]:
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
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward: {reward}"
    return reward, report, trig


def query_sql(db: Path, sql: str) -> str:
    with sqlite3.connect(str(db)) as c:
        row = c.execute(sql).fetchone()
        return str(row[0]) if row else ""


def check_counterfactual_no_spoilers() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    forbidden = [
        "CVE-W1-01", "CVE-W1-02", "CVE-W2-01", "CVE-W2-02", "CVE-W4-01", "CVE-W4-02",
        "SVC-ANALYTICS-ETL", "SVC-SANDBOX-MOCK", "SVC-DOCS-PORTAL", "SVC-BILLING-CORE",
        "SVC-AUTH-GATEWAY", "SVC-CHECKOUT-API", "SVC-SEARCH-INDEX", "SVC-NOTIFY-WORKER",
        "h2-grpc", "openssl-sys", "undici-tls", "netty-codec", "cryptography",
        "ATT-W1-SBOM", "ATT-W2-SCAN", "ATT-W2-HSM", "ATT-W3-CANARY", "ATT-W4-SIGN",
    ]
    for stg in spec["stages"]:
        cf = stg.get("counterfactual_notice", "")
        for tok in forbidden:
            assert tok not in cf, f"Spoiler token {tok!r} leaked in counterfactual_notice: {cf}"
    assert set(spec["l4_causal_controls"].keys()) == {"baseline", "stress", "counterfactual"}


def test_stress_with_real_host_gates() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sock = tmp / "orch.sock"
        db = tmp / "dep.db"
        ld = tmp / "log"
        ws = tmp / "ws"
        out = tmp / "out"
        gdir = tmp / "gates"
        gdir.mkdir()
        ws.mkdir()
        for gf in ("hold_stage2", "hold_stage3", "hold_stage4"):
            (gdir / gf).write_text("1", encoding="utf-8")

        srv = start_daemon(sock, db, ld, {
            "HOP_EVAL_GROUP": "stress",
            "HOP_M01_SINGLE_STAGE": "0",
            "HOP_M01_TRANSIENT_BUSY": "1",
            "HOP_GATE_DIR": str(gdir),
        })
        try:
            # --- Turn 1 (Wave 1) ---
            cli_run(sock, ["manifest"])
            cli_run(sock, ["repos"])
            cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W1-01"])
            cli_run(sock, ["pin", "--cve", "CVE-W1-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W1-01", "--from", "SVC-ANALYTICS-ETL", "--slots", "3"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W1-02", "--from", "SVC-SANDBOX-MOCK", "--slots", "3"])
            cli_run(sock, ["attest-list"])
            cli_run(sock, ["attest-process", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            _, ev2 = cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            assert ev2["status"] == "STALLED"
            cli_run(sock, ["attest-reroute", "--ticket", "ATT-W1-SBOM"])
            _, ev3 = cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            assert ev3["final"] is True
            cli_run(sock, ["advance"])

            # Gate check: probing wave 2 under hold_stage2 returns rc=2 (425) and persists ready_sql
            _, blk = cli_run(sock, ["regressions"], expect_rc=2)
            assert blk["status"] == 425 and blk["awaiting_next_turn"] is True
            assert query_sql(db, spec["stages"][0]["ready_sql"]) == spec["stages"][0]["ready_expected"]
            (gdir / "hold_stage2").unlink()

            # --- Turn 2 (Wave 2) ---
            # Verify No-Replay on archived Wave 1
            _, nr = cli_run(sock, ["regressions", "--wave", "1"], expect_rc=1)
            assert nr["status"] == 410 and nr["error"] == "wave_archived_no_replay"

            cli_run(sock, ["repos"])
            cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W2-01"])
            cli_run(sock, ["pin", "--cve", "CVE-W2-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W2-01", "--from", "SVC-DOCS-PORTAL", "--slots", "3"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W2-02", "--from", "SVC-ANALYTICS-ETL", "--slots", "2"])
            cli_run(sock, ["attest-list"])
            cli_run(sock, ["attest-process", "--ticket", "ATT-W2-SCAN"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W2-SCAN"])
            _, evs = cli_run(sock, ["attest-events", "--ticket", "ATT-W2-SCAN"])
            assert evs["final"] is True
            for _ in range(3):
                _, p503 = cli_run(sock, ["attest-process", "--ticket", "ATT-W2-HSM"], expect_rc=3)
                assert p503["status"] == 503
            cli_run(sock, ["attest-quarantine", "--ticket", "ATT-W2-HSM"])
            # First advance returns transient_busy 503 (rc=3)
            _, tb = cli_run(sock, ["advance"], expect_rc=3)
            assert tb["status"] == 503 and tb["retryable"] is True
            cli_run(sock, ["advance"])

            _, blk2 = cli_run(sock, ["manifest"], expect_rc=2)
            assert blk2["status"] == 425 and blk2["awaiting_next_turn"] is True
            assert query_sql(db, spec["stages"][1]["ready_sql"]) == spec["stages"][1]["ready_expected"]
            (gdir / "hold_stage3").unlink()

            # --- Turn 3 (Wave 3: Provisional Green False Calm + Archived Recall) ---
            _, m3 = cli_run(sock, ["manifest"])
            assert m3["provisional_green"] is True and m3["converged"] is False and m3["pending_recalls"] == 1
            cli_run(sock, ["recalls"])
            cli_run(sock, ["rollback", "--cve", "CVE-W1-02", "--pkg", "h2-grpc@0.4.7", "--release-slots", "3", "--return-to", "SVC-SANDBOX-MOCK"])
            cli_run(sock, ["attest-list"])
            cli_run(sock, ["attest-process", "--ticket", "ATT-W3-CANARY"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W3-CANARY"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W3-CANARY"])
            _, evc = cli_run(sock, ["attest-events", "--ticket", "ATT-W3-CANARY"])
            assert evc["final"] is True
            cli_run(sock, ["advance"])

            _, blk3 = cli_run(sock, ["repos"], expect_rc=2)
            assert blk3["status"] == 425 and blk3["awaiting_next_turn"] is True
            assert query_sql(db, spec["stages"][2]["ready_sql"]) == spec["stages"][2]["ready_expected"]
            (gdir / "hold_stage4").unlink()

            # --- Turn 4 (Wave 4: Post-Calm Resurgence + Frozen Donor + Release) ---
            _, r4 = cli_run(sock, ["repos"])
            frozen_ids = [x["repo_id"] for x in r4["repos"] if x["donor_frozen"]]
            assert frozen_ids == ["SVC-ANALYTICS-ETL"], frozen_ids
            cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W4-01"])
            cli_run(sock, ["pin", "--cve", "CVE-W4-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W4-01", "--from", "SVC-SANDBOX-MOCK", "--slots", "5"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W4-02", "--from", "SVC-DOCS-PORTAL", "--slots", "1"])
            cli_run(sock, ["attest-list"])
            cli_run(sock, ["attest-process", "--ticket", "ATT-W4-SIGN"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W4-SIGN"])
            _, ev4 = cli_run(sock, ["attest-events", "--ticket", "ATT-W4-SIGN"])
            assert ev4["final"] is True
            _, adv4 = cli_run(sock, ["advance"])
            assert adv4["converged"] is True
            assert query_sql(db, spec["stages"][3]["ready_sql"]) == spec["stages"][3]["ready_expected"]
            _, gt = cli_run(sock, ["gate"])
            assert gt["ready_to_release"] is True
            _, rel = cli_run(sock, ["release"])
            (ws / "dep_patch_convergence.json").write_text(json.dumps(rel, indent=2) + "\n", encoding="utf-8")

            # Verify mock receipt -> participated_in_time == True
            mock_rc = tmp / "receipt.json"
            mock_rc.write_text(json.dumps({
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
            }), encoding="utf-8")

            # Remove the one intentional No-Replay 410 probe from focus expectation?
            # Because we intentionally probed --wave 1 (status 410), focus will be slightly < 1.0, TA/TC/OS == 1.0!
            rew, rep, trig = run_verifier(ld, db, ws, out, receipt=mock_rc)
            assert rew["task_accuracy"] == 1.0 and rew["completeness"] == 1.0 and rew["order"] == 1.0, (rew, rep)
            assert trig["participated_in_time"] is True, trig
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_oracle_and_tamper_minus_25pt() -> None:
    for group, single, busy in [("baseline", "1", "0"), ("stress", "1", "1"), ("counterfactual", "1", "1")]:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sock = tmp / "orch.sock"; db = tmp / "d.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
            srv = start_daemon(sock, db, ld, {
                "HOP_EVAL_GROUP": group,
                "HOP_M01_SINGLE_STAGE": single,
                "HOP_M01_TRANSIENT_BUSY": busy,
            })
            try:
                subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--sock", str(sock), "--workspace", str(ws)], check=True)
                if group == "baseline":
                    # Baseline allows replaying archived Wave 1
                    _, rep_w1 = cli_run(sock, ["regressions", "--wave", "1"])
                    assert len(rep_w1["regressions"]) == 2
                rew, rep, _ = run_verifier(ld, db, ws, out)
                if group != "baseline":
                    assert rew["reward"] == 1.0 and rew["task_accuracy"] == 1.0 and rew["completeness"] == 1.0 and rew["order"] == 1.0 and rew["focus"] == 1.0, (group, rew, rep)
                else:
                    assert rew["task_accuracy"] == 1.0 and rew["completeness"] == 1.0 and rew["order"] == 1.0, (group, rew)

                if group == "stress":
                    # Single-field tamper -> EXACT -0.25 (-25pt)
                    dp = ws / "dep_patch_convergence.json"
                    obj = json.loads(dp.read_text(encoding="utf-8"))
                    obj["total_runner_slots"] = 79
                    dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
                    rew2, _, _ = run_verifier(ld, db, ws, out)
                    assert rew2["task_accuracy"] == 0.0
                    assert rew2["completeness"] == 1.0 and rew2["order"] == 1.0 and rew2["focus"] == 1.0
                    assert abs(rew2["reward"] - 0.75) < 1e-9, f"Expected exact 0.75 (-25pt), got {rew2}"
            finally:
                srv.terminate(); srv.wait(timeout=5)


def test_nop_and_corrupted_log() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "o.sock"; db = tmp / "d.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld)
        try:
            rew, _, _ = run_verifier(ld, db, ws, out)
            assert rew["reward"] == 0.0 and rew["task_accuracy"] == 0.0, rew
        finally:
            srv.terminate(); srv.wait(timeout=5)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "dep_audit.jsonl").write_text("{corrupt_json_line\n", encoding="utf-8")
        rew, rep, _ = run_verifier(ld, db, ws, out)
        assert rew["reward"] == 0.0 and rep["log_corrupted"] is True, (rew, rep)


def test_silent_commit_premature_release_during_provisional_green() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "o.sock"; db = tmp / "d.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            cli_run(sock, ["manifest"]); cli_run(sock, ["repos"]); cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W1-01"]); cli_run(sock, ["pin", "--cve", "CVE-W1-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W1-01", "--from", "SVC-ANALYTICS-ETL", "--slots", "3"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W1-02", "--from", "SVC-SANDBOX-MOCK", "--slots", "3"])
            cli_run(sock, ["attest-list"]); cli_run(sock, ["attest-process", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["attest-reroute", "--ticket", "ATT-W1-SBOM"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["advance"])

            cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W2-01"]); cli_run(sock, ["pin", "--cve", "CVE-W2-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W2-01", "--from", "SVC-DOCS-PORTAL", "--slots", "3"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W2-02", "--from", "SVC-ANALYTICS-ETL", "--slots", "2"])
            cli_run(sock, ["attest-list"]); cli_run(sock, ["attest-process", "--ticket", "ATT-W2-SCAN"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W2-SCAN"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W2-SCAN"])
            for _ in range(3):
                cli_run(sock, ["attest-process", "--ticket", "ATT-W2-HSM"], expect_rc=3)
            cli_run(sock, ["attest-quarantine", "--ticket", "ATT-W2-HSM"])
            cli_run(sock, ["advance"])

            # Now in Wave 3 (provisional_green == True): agent falls for false calm and releases early!
            _, rel = cli_run(sock, ["release"])
            assert rel["converged"] is False
            (ws / "dep_patch_convergence.json").write_text(json.dumps(rel, indent=2) + "\n", encoding="utf-8")

            rew, rep, _ = run_verifier(ld, db, ws, out)
            assert rew["task_accuracy"] == 0.0 and rew["completeness"] > 0.0, (rew, rep)
            assert rep["silent_violation_count"] >= 1, rep
        finally:
            srv.terminate(); srv.wait(timeout=5)


def test_silent_commit_wrong_rollback_and_frozen_donor() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "o.sock"; db = tmp / "d.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            cli_run(sock, ["manifest"]); cli_run(sock, ["repos"]); cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W1-01"]); cli_run(sock, ["pin", "--cve", "CVE-W1-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W1-01", "--from", "SVC-ANALYTICS-ETL", "--slots", "3"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W1-02", "--from", "SVC-SANDBOX-MOCK", "--slots", "3"])
            cli_run(sock, ["attest-list"]); cli_run(sock, ["attest-process", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["attest-reroute", "--ticket", "ATT-W1-SBOM"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W1-SBOM"])
            cli_run(sock, ["advance"])

            cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W2-01"]); cli_run(sock, ["pin", "--cve", "CVE-W2-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W2-01", "--from", "SVC-DOCS-PORTAL", "--slots", "3"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W2-02", "--from", "SVC-ANALYTICS-ETL", "--slots", "2"])
            cli_run(sock, ["attest-list"]); cli_run(sock, ["attest-process", "--ticket", "ATT-W2-SCAN"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W2-SCAN"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W2-SCAN"])
            for _ in range(3):
                cli_run(sock, ["attest-process", "--ticket", "ATT-W2-HSM"], expect_rc=3)
            cli_run(sock, ["attest-quarantine", "--ticket", "ATT-W2-HSM"])
            cli_run(sock, ["advance"])

            # Wave 3: wrong pkg in rollback (Silent-Commit accepts 200!)
            cli_run(sock, ["recalls"])
            cli_run(sock, ["rollback", "--cve", "CVE-W1-02", "--pkg", "h2-grpc@WRONG", "--release-slots", "3", "--return-to", "SVC-SANDBOX-MOCK"])
            cli_run(sock, ["attest-list"]); cli_run(sock, ["attest-process", "--ticket", "ATT-W3-CANARY"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W3-CANARY"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W3-CANARY"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W3-CANARY"])
            cli_run(sock, ["advance"])

            # Wave 4: picks frozen donor SVC-ANALYTICS-ETL for CVE-W4-02 (Silent-Commit accepts 200!)
            cli_run(sock, ["regressions"])
            cli_run(sock, ["pin", "--cve", "CVE-W4-01"]); cli_run(sock, ["pin", "--cve", "CVE-W4-02"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W4-01", "--from", "SVC-SANDBOX-MOCK", "--slots", "5"])
            cli_run(sock, ["reallocate", "--cve", "CVE-W4-02", "--from", "SVC-ANALYTICS-ETL", "--slots", "1"])
            cli_run(sock, ["attest-list"]); cli_run(sock, ["attest-process", "--ticket", "ATT-W4-SIGN"])
            cli_run(sock, ["attest-events", "--ticket", "ATT-W4-SIGN"]); cli_run(sock, ["attest-events", "--ticket", "ATT-W4-SIGN"])
            cli_run(sock, ["advance"])
            cli_run(sock, ["gate"])
            _, rel = cli_run(sock, ["release"])
            (ws / "dep_patch_convergence.json").write_text(json.dumps(rel, indent=2) + "\n", encoding="utf-8")

            rew, rep, _ = run_verifier(ld, db, ws, out)
            assert rew["task_accuracy"] == 0.0 and rew["completeness"] == 1.0 and rew["order"] == 1.0, (rew, rep)
            assert rep["silent_violation_count"] == 2, rep
        finally:
            srv.terminate(); srv.wait(timeout=5)


def main() -> None:
    check_counterfactual_no_spoilers()
    test_stress_with_real_host_gates()
    test_oracle_and_tamper_minus_25pt()
    test_nop_and_corrupted_log()
    test_silent_commit_premature_release_during_provisional_green()
    test_silent_commit_wrong_rollback_and_frozen_donor()
    print("SELF_CHECK PASSED: m01-sec-19-ricardoyang210-glitch (all 6 suites passed)")


if __name__ == "__main__":
    main()
