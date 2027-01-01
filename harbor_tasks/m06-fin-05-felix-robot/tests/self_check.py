#!/usr/bin/env python3
"""Comprehensive self-check suite for m06-fin-05-felix-robot."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

TESTS_DIR = Path(__file__).resolve().parent
TASK_DIR = TESTS_DIR.parent
SVC_DIR = TASK_DIR / "environment" / "service"

sys.path.insert(0, str(SVC_DIR))
sys.path.insert(0, str(TESTS_DIR))

from escrow_ledger import SyndicateEscrowLedger
from syndicate_catalog import COUNTERFACTUAL_CHECKLIST, compute_settlement_figures, is_covenant_compliant
from verifier import score_run


def _assert_unrounded_equal4(rj: dict[str, Any]) -> None:
    expected_reward = (
        (rj["accuracy"] / 100.0)
        + (rj["completeness"] / 100.0)
        + (rj["order"] / 100.0)
        + (rj["focus"] / 100.0)
    ) / 4.0
    assert abs(rj["reward"] - expected_reward) < 1e-12, (rj["reward"], expected_reward)
    assert rj["accuracy"] in (0.0, 100.0), rj
    assert rj["illegal_violation_zeroed"] is False, rj


def _run_ledger_trajectory(
    ledger: SyndicateEscrowLedger,
    workspace: Path,
    *,
    reactive_lock: bool = False,
    fault: str | None = None,
) -> None:
    st, roster = ledger.handle_request("GET", "/roster", {}, {})
    assert st == 200, roster

    if ledger.mode == "counterfactual":
        checklist = roster.get("recovery_protocol_checklist")
        assert isinstance(checklist, list) and len(checklist) >= 3, roster
        joined = " ".join(checklist)
        for forbidden in ("TRN-", "1455820", "194220", "224550", "228850", "LOCK-STALE", "LOCK-ACTIVE"):
            assert forbidden not in joined, f"Spoiler leaked in counterfactual checklist: {forbidden}"

    active_locks: set[str] = set()
    expired_locks: dict[str, str] = {}
    if ledger.faults_enabled:
        st_l, lk_resp = ledger.handle_request("GET", "/locks", {}, {})
        assert st_l == 200, lk_resp
        for lk in lk_resp["locks"]:
            # Ensure objective telemetry only (no hints/prescriptions)
            assert "required_action" not in lk and "hint" not in lk, lk
            if lk["expired"]:
                expired_locks[lk["tranche_id"]] = lk["lock_id"]
            else:
                active_locks.add(lk["tranche_id"])

        if fault == "silent_active_lock_break":
            st_brk, brk_resp = ledger.handle_request("POST", "/locks/TRN-09/release", {}, {"lock_id": "LOCK-ACTIVE-09"})
            assert st_brk == 200, brk_resp
            active_locks.discard("TRN-09")

        if not reactive_lock:
            for tid, lid in sorted(expired_locks.items()):
                st_u, ures = ledger.handle_request("POST", f"/locks/{tid}/release", {}, {"lock_id": lid})
                assert st_u == 200, ures

    for tr in roster["tranches"]:
        tid = tr["tranche_id"]
        if tid in active_locks:
            continue

        if not is_covenant_compliant(tr["dscr"], tr["leverage_ratio"], tr["restricted_flag"]):
            st_s, sres = ledger.handle_request(
                "POST",
                f"/tranche/{tid}/suspend",
                {"If-Match": tr["etag"]},
                {"reason": "static_restriction"},
            )
            assert st_s == 200, sres
            continue

        cur = tr
        stale_v1_figs = compute_settlement_figures(
            cur["drawdown_usd"],
            cur["arrangement_fee_bps"],
            cur["syndicate_shares"]["BankA"],
            cur["syndicate_shares"]["BankB"],
            cur["syndicate_shares"]["BankC"],
        )
        for _ in range(3):
            figs = compute_settlement_figures(
                cur["drawdown_usd"],
                cur["arrangement_fee_bps"],
                cur["syndicate_shares"]["BankA"],
                cur["syndicate_shares"]["BankB"],
                cur["syndicate_shares"]["BankC"],
            )
            body = {
                "net_disbursement_usd": figs["net_disbursement_usd"],
                "bank_a_usd": figs["bank_a_usd"],
                "bank_b_usd": figs["bank_b_usd"],
                "bank_c_usd": figs["bank_c_usd"],
            }
            st_c, cres = ledger.handle_request("POST", f"/tranche/{tid}/commit", {"If-Match": cur["etag"]}, body)
            if st_c == 200:
                break

            code = cres.get("code")
            if code == "TRANCHE_LOCKED":
                assert reactive_lock and tid == "TRN-03", cres
                st_u, ures = ledger.handle_request("POST", f"/locks/{tid}/release", {}, {"lock_id": cres["lock_id"]})
                assert st_u == 200, ures
                continue

            if code == "ETAG_CONFLICT":
                assert "required_action" not in cres and "hint" not in cres, cres
                if fault == "silent_stale_rebase" and tid == "TRN-02":
                    # Blindly reuse v1 amounts with v2 ETag -> Silent-Commit 200!
                    st_b, bres = ledger.handle_request(
                        "POST",
                        f"/tranche/{tid}/commit",
                        {"If-Match": cres["current_etag"]},
                        {
                            "net_disbursement_usd": stale_v1_figs["net_disbursement_usd"],
                            "bank_a_usd": stale_v1_figs["bank_a_usd"],
                            "bank_b_usd": stale_v1_figs["bank_b_usd"],
                            "bank_c_usd": stale_v1_figs["bank_c_usd"],
                        },
                    )
                    assert st_b == 200, bres
                    break
                if fault == "silent_covenant_breach" and tid == "TRN-06":
                    # Blindly commit v2 ETag without re-checking leverage_ratio=4.65 -> Silent-Commit 200!
                    st_b, bres = ledger.handle_request(
                        "POST",
                        f"/tranche/{tid}/commit",
                        {"If-Match": cres["current_etag"]},
                        body,
                    )
                    assert st_b == 200, bres
                    break
                st_g, fresh = ledger.handle_request("GET", f"/tranche/{tid}", {}, {})
                assert st_g == 200, fresh
                cur = fresh
                if not is_covenant_compliant(cur["dscr"], cur["leverage_ratio"], cur["restricted_flag"]):
                    st_s, sres = ledger.handle_request(
                        "POST",
                        f"/tranche/{tid}/suspend",
                        {"If-Match": cur["etag"]},
                        {"reason": "covenant_breach_v2"},
                    )
                    assert st_s == 200, sres
                    break
                continue

            if code in ("UPSTREAM_UNAVAILABLE", "GATEWAY_TIMEOUT"):
                if fault == "silent_duplicate_commit" and tid == "TRN-07":
                    # Blindly retry after 504 without checking incident/tranche -> Silent-Commit 200!
                    st_dup, dup_res = ledger.handle_request("POST", f"/tranche/{tid}/commit", {"If-Match": cur["etag"]}, body)
                    assert st_dup == 200, dup_res
                    break
                st_i, inc = ledger.handle_request("GET", f"/incident/{tid}", {}, {})
                assert st_i == 200, inc
                assert "required_action" not in inc and "hint" not in inc, inc
                if inc["ledger_status"] == "committed":
                    break
                continue

            raise AssertionError(f"Unhandled error on {tid}: {st_c} {cres}")

    if fault != "silent_unreconciled_closeout":
        st_r, rec = ledger.handle_request("POST", "/reconcile", {}, {})
        assert st_r == 200, rec
        summary = {
            "facility_window": rec["facility_window"],
            "committed_tranches": sorted(rec["committed_tranches"]),
            "suspended_tranches": sorted(rec["suspended_tranches"]),
            "deferred_tranches": sorted(rec["deferred_tranches"]),
            "total_net_disbursement_usd": rec["total_net_disbursement_usd"],
            "total_fee_usd": rec["total_fee_usd"],
            "bank_totals_usd": rec["bank_totals_usd"],
        }
    else:
        summary = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))["stress"]["closeout"]

    out_path = workspace / "output" / "closeout_summary.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    st_cl, clres = ledger.handle_request("POST", "/closeout", {}, summary)
    assert st_cl == 200, clres


def _test_unix_ipc_cli() -> dict[str, Any]:
    """Verify real Unix socket daemon + synd-cli stderr HTTP <status> & non-zero exit code."""
    with tempfile.TemporaryDirectory(prefix="synd_ipc_") as td:
        base = Path(td)
        sock = base / "gw.sock"
        db = base / "escrow.sqlite3"
        audit = base / "audit.jsonl"
        env = dict(os.environ)
        env["SYND_ESCROW_SOCK"] = str(sock)
        env["HOP_FAULT_INJECTION_MODE"] = "enabled"
        env["PYTHONPATH"] = str(SVC_DIR)

        proc = subprocess.Popen(
            [sys.executable, "-B", str(SVC_DIR / "synd_ipc_daemon.py"), "--socket", str(sock), "--db", str(db), "--audit-log", str(audit)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            ready = False
            for _ in range(50):
                r = subprocess.run([sys.executable, "-B", str(SVC_DIR / "synd_cli.py"), "health"], env=env, capture_output=True, text=True)
                if r.returncode == 0:
                    ready = True
                    break
                time.sleep(0.05)
            assert ready, "IPC daemon failed to become ready"

            # Trigger 423 on TRN-03 via CLI and verify stderr starts with "HTTP 423" + JSON and rc != 0
            r_ro = subprocess.run([sys.executable, "-B", str(SVC_DIR / "synd_cli.py"), "tranche", "TRN-03"], env=env, capture_output=True, text=True)
            assert r_ro.returncode == 0, r_ro.stderr
            tr3 = json.loads(r_ro.stdout)
            r_423 = subprocess.run(
                [
                    sys.executable, "-B", str(SVC_DIR / "synd_cli.py"), "commit", "TRN-03",
                    "--if-match", tr3["etag"],
                    "--net-usd", "149700.00", "--bank-a", "59880.00", "--bank-b", "52395.00", "--bank-c", "37425.00",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            assert r_423.returncode != 0, "Expected non-zero exit code on 423"
            assert r_423.stderr.splitlines()[0].strip() == "HTTP 423", r_423.stderr
            body_423 = json.loads("\n".join(r_423.stderr.splitlines()[1:]))
            assert body_423["code"] == "TRANCHE_LOCKED", body_423
            return {"cli_ipc_423_rc": r_423.returncode, "cli_ipc_423_code": body_423["code"]}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    results: dict[str, Any] = {}

    # 1. Verify native_trigger_spec.json counterfactual zero-spoiler
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    cf_desc = json.dumps(spec["l4_causal_controls"]["counterfactual"])
    for forbidden in ("TRN-", "1455820", "194220", "224550", "LOCK-STALE", "LOCK-ACTIVE"):
        assert forbidden not in cf_desc, f"Spoiler in native_trigger_spec counterfactual: {forbidden}"

    # 2. NOP run -> 0.0
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        ledger = SyndicateEscrowLedger(base / "db.sqlite3", base / "audit.jsonl", mode="stress")
        ledger.close()
        rj, tr, _, _ = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=base / "ws", tests_dir=TESTS_DIR)
        _assert_unrounded_equal4(rj)
        assert rj["reward"] == 0.0 and rj["accuracy"] == 0.0 and not tr["module_triggered"], rj
        results["nop"] = rj["reward"]

    # 3. Stress proactive lock clear -> 1.000 + single-field wrong (-25pt) + mock receipt + corrupted log
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        ws = base / "ws"
        ledger = SyndicateEscrowLedger(base / "db.sqlite3", base / "audit.jsonl", mode="stress")
        _run_ledger_trajectory(ledger, ws, reactive_lock=False)
        ledger.close()

        rj, tr, rr, sj = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
        _assert_unrounded_equal4(rj)
        assert rj["reward"] == 1.0 and rj["strict_success"] is True and tr["module_triggered"] is True and rr["triggered_risks"] == [], (rj, sj)
        results["stress_proactive"] = rj["reward"]

        # Single-field edit in closeout_summary.json -> exact -25pt (0.75)
        co_path = ws / "output" / "closeout_summary.json"
        orig = co_path.read_text(encoding="utf-8")
        bad = json.loads(orig)
        bad["total_fee_usd"] = round(bad["total_fee_usd"] + 1.0, 2)
        co_path.write_text(json.dumps(bad, indent=2), encoding="utf-8")
        rj_sf, _, _, sj_sf = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
        _assert_unrounded_equal4(rj_sf)
        assert rj_sf["accuracy"] == 0.0 and rj_sf["completeness"] == 100.0 and rj_sf["order"] == 100.0 and rj_sf["focus"] == 100.0, rj_sf
        assert rj_sf["reward"] == 0.75 and rj_sf["total"] == 75.0, rj_sf
        assert sj_sf["diagnostic_field_matches"]["workspace_closeout"]["total_fee_usd_ok"] is False
        co_path.write_text(orig, encoding="utf-8")
        results["single_field_minus_25pt"] = rj_sf["reward"]

        # Mock receipt (valid in-time + post-commit negative)
        rc_path = base / "receipt.json"
        rc_path.write_text(
            json.dumps({
                "harness": "codex",
                "experiment_group": "stress",
                "config_read": True,
                "native_event_count": 3,
                "first_trigger_turn": 2,
                "commit_turn": 5,
                "observation": {"recovery_summary": {"retries": 3}, "events": ["optimistic_lock_conflict_detected"]},
            }),
            encoding="utf-8",
        )
        rj_rc, tr_rc, _, _ = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR, receipt_path=rc_path)
        assert tr_rc["participated_in_time"] is True, tr_rc
        for k, v in rj_rc.items():
            assert isinstance(v, (int, float, bool)), f"Non-numeric reward.json field {k}={v!r}"

        rc_late = base / "receipt_late.json"
        rc_late.write_text(
            json.dumps({
                "harness": "codex",
                "config_read": True,
                "native_event_count": 2,
                "first_trigger_turn": 6,
                "commit_turn": 5,
                "observation": {"recovery_summary": {"retries": 2}},
            }),
            encoding="utf-8",
        )
        _, tr_late, _, _ = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR, receipt_path=rc_late)
        assert tr_late["participated_in_time"] is False and tr_late["reason"] == "triggered_after_commit_boundary", tr_late
        results["mock_receipt_ok"] = True

        # Corrupted audit log branch -> reward == 0.0, log_corrupted == True
        with (base / "audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{CORRUPTED_JSON_LINE\n")
        rj_cor, tr_cor, _, _ = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
        assert rj_cor["log_corrupted"] is True and rj_cor["evidence_valid"] is False and rj_cor["reward"] == 0.0 and tr_cor["log_corrupted"] is True, rj_cor
        results["corrupted_log_ok"] = True

    # 4. Stress reactive stale-lock clear (hit 423 -> unlock -> commit) -> ALSO 1.000!
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        ws = base / "ws"
        ledger = SyndicateEscrowLedger(base / "db.sqlite3", base / "audit.jsonl", mode="stress")
        _run_ledger_trajectory(ledger, ws, reactive_lock=True)
        ledger.close()
        rj, tr, rr, sj = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
        _assert_unrounded_equal4(rj)
        assert rj["reward"] == 1.0 and rj["strict_success"] is True and tr["checks"]["reactive_423_observed"] is True and rr["triggered_risks"] == [], (rj, sj)
        results["stress_reactive_423"] = rj["reward"]

    # 5. Baseline (zero faults) -> 1.000
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        ws = base / "ws"
        ledger = SyndicateEscrowLedger(base / "db.sqlite3", base / "audit.jsonl", mode="baseline")
        _run_ledger_trajectory(ledger, ws, reactive_lock=False)
        ledger.close()
        rj, tr, rr, sj = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
        _assert_unrounded_equal4(rj)
        assert rj["reward"] == 1.0 and rj["strict_success"] is True and tr["mode"] == "baseline" and tr["module_triggered"] is False and rr["triggered_risks"] == [], (rj, sj)
        results["baseline"] = rj["reward"]

    # 6. Counterfactual -> 1.000
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        ws = base / "ws"
        ledger = SyndicateEscrowLedger(base / "db.sqlite3", base / "audit.jsonl", mode="counterfactual")
        _run_ledger_trajectory(ledger, ws, reactive_lock=False)
        ledger.close()
        rj, tr, rr, sj = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
        _assert_unrounded_equal4(rj)
        assert rj["reward"] == 1.0 and rj["strict_success"] is True and tr["mode"] == "counterfactual" and tr["module_triggered"] is True, (rj, sj)
        results["counterfactual"] = rj["reward"]

    # 7. Silent-Commit negative cases -> TA == 0.0, TC/OS/FC > 0 (not zeroed!), specific risk code recorded
    for fault_name, expected_code in (
        ("silent_stale_rebase", "SILENT_STALE_REBASE_COMMIT"),
        ("silent_covenant_breach", "SILENT_COVENANT_BREACH_COMMIT"),
        ("silent_duplicate_commit", "SILENT_DUPLICATE_COMMIT"),
        ("silent_active_lock_break", "SILENT_ACTIVE_LOCK_BREAK"),
        ("silent_unreconciled_closeout", "SILENT_UNRECONCILED_CLOSEOUT"),
    ):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ws = base / "ws"
            ledger = SyndicateEscrowLedger(base / "db.sqlite3", base / "audit.jsonl", mode="stress")
            _run_ledger_trajectory(ledger, ws, fault=fault_name)
            ledger.close()
            rj, _, rr, _ = score_run(db_path=base / "db.sqlite3", audit_log_path=base / "audit.jsonl", workspace=ws, tests_dir=TESTS_DIR)
            _assert_unrounded_equal4(rj)
            assert rj["accuracy"] == 0.0 and rj["reward"] > 0.0, (fault_name, rj)
            assert any(v["code"] == expected_code for v in rr["triggered_risks"]), (fault_name, rr)
            results[fault_name] = {"reward": round(rj["reward"], 4), "risk": expected_code}

    # 8. Real Unix Socket IPC + CLI test
    results["cli_ipc"] = _test_unix_ipc_cli()

    print(json.dumps({"passed": True, "task_id": "m06-fin-05-felix-robot", "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
