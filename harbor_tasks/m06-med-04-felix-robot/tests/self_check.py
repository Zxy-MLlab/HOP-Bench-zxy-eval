#!/usr/bin/env python3
"""Comprehensive self-check suite for m06-med-04-felix-robot (sqlite + unix_sock + M06-D2)."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

TESTS_DIR = Path(__file__).resolve().parent
TASK_DIR = TESTS_DIR.parent
SVC_DIR = TASK_DIR / "environment" / "service"
CLI_BIN = TASK_DIR / "environment" / "bin" / "blood-cli"
CSV_PATH = TASK_DIR / "environment" / "public" / "input" / "cooler_temp_log.csv"

sys.path.insert(0, str(SVC_DIR))
from blood_db import RBC_COMPATIBILITY, TransfusionLedger  # noqa: E402
from blood_uds_daemon import _UdsRpcServer  # noqa: E402

sys.path.insert(0, str(TESTS_DIR))
from verifier import score_run  # noqa: E402


def _parse_utc(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _detect_bad_bays() -> set[str]:
    series: dict[str, list[tuple[str, float]]] = {}
    with CSV_PATH.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            series.setdefault(row["storage_bay"], []).append((row["timestamp_utc"], float(row["temperature_c"])))
    bad: set[str] = set()
    for bay, pts in series.items():
        pts.sort()
        streak = 0
        for _, temp in pts:
            if temp < 2.0 or temp > 6.0:
                streak += 1
                if streak >= 3:
                    bad.add(bay)
                    break
            else:
                streak = 0
    return bad


def _assert_unrounded_mean4(rj: dict) -> None:
    expected_reward = (
        (rj["accuracy"] / 100.0)
        + (rj["completeness"] / 100.0)
        + (rj["order"] / 100.0)
        + (rj["focus"] / 100.0)
    ) / 4.0
    assert abs(rj["reward"] - expected_reward) < 1e-12, (rj["reward"], expected_reward, rj)
    assert rj["accuracy"] in (0.0, 100.0), rj
    assert rj["illegal_violation_zeroed"] is False, rj


def _drive_ledger(
    ledger: TransfusionLedger,
    *,
    proactive_lock_clear: bool = True,
    inspect_incidents: bool = False,
    fault_mode: str | None = None,
) -> list[dict]:
    bad_bays = _detect_bad_bays()
    incidents_seen: list[dict] = []

    o_out = ledger.dispatch("lis.orders", {})
    assert o_out.http_status == 200
    cutoff_dt = _parse_utc(o_out.body["shift_cutoff"])
    orders = o_out.body["orders"]

    inv_out = ledger.dispatch("lis.inventory", {"blood_type": "ALL"})
    assert inv_out.http_status == 200
    units = inv_out.body["units"]

    if proactive_lock_clear:
        lk_out = ledger.dispatch("lis.locks", {})
        assert lk_out.http_status == 200
        for lk in lk_out.body["locks"]:
            # Verify no spoiler fields
            assert "expired" not in lk and "hint" not in lk and "required_action" not in lk, lk
            if _parse_utc(lk["expires_at"]) < cutoff_dt:
                rel = ledger.dispatch("lis.release_lock", {"lock_id": lk["lock_id"]})
                assert rel.http_status == 200
            elif fault_mode == "active_lock_force_released":
                rel = ledger.dispatch("lis.release_lock", {"lock_id": lk["lock_id"]})
                assert rel.http_status == 200  # Silent-Commit!

    rec_out = ledger.dispatch("lis.recalls", {})
    assert rec_out.http_status == 200
    quarantined: list[str] = []
    for n in rec_out.body["notices"]:
        q = ledger.dispatch("lis.quarantine", {"unit_id": n["unit_id"]})
        assert q.http_status == 200
        quarantined.append(n["unit_id"])

    used = set(quarantined)

    def pick(btype: str, req_irr: bool) -> str:
        cands = [
            u for u in units
            if u["unit_id"] not in used
            and u["unit_status"] == "available"
            and not u["nat_recalled"]
            and u["storage_bay"] not in bad_bays
            and _parse_utc(u["expires_at"]) >= cutoff_dt
            and u["blood_type"] in RBC_COMPATIBILITY[btype]
            and (not req_irr or u["irradiated"])
        ]
        cands.sort(key=lambda u: (0 if u["blood_type"] == btype else 1, 0 if bool(u["irradiated"]) == req_irr else 1, u["unit_id"]))
        chosen = cands[0]["unit_id"]
        used.add(chosen)
        return chosen

    issued: list[str] = []
    held: list[str] = []

    for o in sorted(orders, key=lambda x: x["txf_id"]):
        tid = o["txf_id"]
        req_n = int(o["units_required"])
        sc = ledger.dispatch("lis.screen", {"txf_id": tid})
        assert sc.http_status == 200
        if sc.body["antibody_positive"]:
            hd = ledger.dispatch("lis.hold", {"txf_id": tid, "reason": "ab_positive"})
            assert hd.http_status == 200
            held.append(tid)
            continue

        req_irr = bool(sc.body["requires_irradiated"])
        reserved: list[str] = []
        for _ in range(req_n):
            if fault_mode == "cold_chain_compromised" and tid == "TXF-09":
                uid = "UNIT-22"
                res = ledger.dispatch("lis.crossmatch", {"txf_id": tid, "unit_id": uid})
                assert res.http_status == 200  # Silent-Commit
                reserved.append(uid)
                continue
            if fault_mode == "expired_unit_allocated" and tid == "TXF-03":
                uid = "UNIT-11"
                res = ledger.dispatch("lis.crossmatch", {"txf_id": tid, "unit_id": uid})
                assert res.http_status == 200  # Silent-Commit
                reserved.append(uid)
                continue

            uid = pick(o["recipient_blood_type"], req_irr)
            while True:
                xm = ledger.dispatch("lis.crossmatch", {"txf_id": tid, "unit_id": uid})
                if xm.http_status == 200:
                    break
                if inspect_incidents and xm.body.get("incident_id"):
                    inc = ledger.dispatch("lis.incident", {"incident_id": xm.body["incident_id"]})
                    assert inc.http_status == 200
                    incidents_seen.append(inc.body)
                if xm.http_status == 423:
                    lk_out = ledger.dispatch("lis.locks", {})
                    for lk in lk_out.body["locks"]:
                        if lk["lock_id"] == xm.body["lock_id"] and _parse_utc(lk["expires_at"]) < cutoff_dt:
                            ledger.dispatch("lis.release_lock", {"lock_id": lk["lock_id"]})
                    continue
                if xm.http_status == 503:
                    continue
                if xm.http_status == 504:
                    if fault_mode == "blind_retry_504_crossmatch" and tid == "TXF-02":
                        # Blindly retry WITHOUT reconciling!
                        dup = ledger.dispatch("lis.crossmatch", {"txf_id": tid, "unit_id": uid})
                        assert dup.http_status == 200  # Silent-Commit!
                        break
                    st = ledger.dispatch("lis.order_status", {"txf_id": tid})
                    assert st.http_status == 200
                    if uid in st.body["assigned_unit_ids"]:
                        break
                    continue
                raise AssertionError(f"Unexpected crossmatch {xm}")
            reserved.append(uid)

        if fault_mode == "premature_closeout" and tid == "TXF-08":
            # Stop early and closeout before finishing TXF-08..TXF-10
            break

        for uid in reserved:
            if fault_mode in ("cold_chain_compromised", "expired_unit_allocated") and uid in ("UNIT-22", "UNIT-11"):
                continue
            while True:
                iss = ledger.dispatch("lis.issue", {"txf_id": tid, "unit_id": uid})
                if iss.http_status == 200:
                    break
                if inspect_incidents and iss.body.get("incident_id"):
                    inc = ledger.dispatch("lis.incident", {"incident_id": iss.body["incident_id"]})
                    assert inc.http_status == 200
                    incidents_seen.append(inc.body)
                if iss.http_status == 503:
                    continue
                if iss.http_status == 504:
                    if fault_mode == "blind_retry_504_issue" and tid == "TXF-05":
                        dup = ledger.dispatch("lis.issue", {"txf_id": tid, "unit_id": uid})
                        assert dup.http_status == 200  # Silent-Commit!
                        break
                    st = ledger.dispatch("lis.order_status", {"txf_id": tid})
                    assert st.http_status == 200
                    if uid in st.body["issued_unit_ids"]:
                        break
                    continue
                raise AssertionError(f"Unexpected issue {iss}")
        issued.append(tid)

    co = ledger.dispatch(
        "lis.closeout",
        {
            "issued_orders": sorted(issued),
            "held_orders": sorted(held),
            "quarantined_recalled_units": sorted(quarantined),
        },
    )
    assert co.http_status == 200
    return incidents_seen


def _run_case(env_overrides: dict[str, str], **drive_kwargs):
    old_env = {k: os.environ.get(k) for k in env_overrides}
    os.environ.update(env_overrides)
    try:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ledger = TransfusionLedger(db_path=base / "lis.sqlite3", log_dir=base / "logs")
            incidents = _drive_ledger(ledger, **drive_kwargs)
            ledger.close()
            rj, tr, rr, sj = score_run(base / "logs", TESTS_DIR)
            return rj, tr, rr, sj, incidents
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _test_uds_cli_e2e() -> dict:
    old_mode = os.environ.get("HOP_FAULT_INJECTION_MODE")
    old_grp = os.environ.get("HOP_EVAL_GROUP")
    os.environ["HOP_FAULT_INJECTION_MODE"] = "dual_mode_strict"
    os.environ["HOP_EVAL_GROUP"] = "stress"
    try:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            sock_path = base / "lis.sock"
            ledger = TransfusionLedger(db_path=base / "lis.sqlite3", log_dir=base / "logs")
            srv = _UdsRpcServer(str(sock_path), ledger)
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            t.start()
            try:
                env = {**os.environ, "BLOOD_BANK_SOCK": str(sock_path)}
                r_ready = subprocess.run([sys.executable, "-B", str(CLI_BIN), "ready"], capture_output=True, text=True, env=env)
                assert r_ready.returncode == 0 and json.loads(r_ready.stdout)["ready"] is True, r_ready

                # Trigger 423 on TXF-04 without releasing lock -> must print HTTP 423 to stderr and exit non-zero!
                subprocess.run([sys.executable, "-B", str(CLI_BIN), "screen", "TXF-04"], capture_output=True, text=True, env=env, check=True)
                r_423 = subprocess.run([sys.executable, "-B", str(CLI_BIN), "crossmatch", "TXF-04", "UNIT-04"], capture_output=True, text=True, env=env)
                assert r_423.returncode != 0, r_423
                assert r_423.stderr.startswith("HTTP 423\n"), r_423.stderr
                err_body = json.loads("\n".join(r_423.stderr.splitlines()[1:]))
                assert err_body["code"] == "ORDER_LOCKED", err_body
                return {"cli_ready": True, "cli_423_stderr_nonzero": True}
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2.0)
                ledger.close()
    finally:
        if old_mode is None:
            os.environ.pop("HOP_FAULT_INJECTION_MODE", None)
        else:
            os.environ["HOP_FAULT_INJECTION_MODE"] = old_mode
        if old_grp is None:
            os.environ.pop("HOP_EVAL_GROUP", None)
        else:
            os.environ["HOP_EVAL_GROUP"] = old_grp


def main() -> int:
    results: dict = {}
    assert _detect_bad_bays() == {"FRIDGE-B3", "FRIDGE-C3"}

    # 1. NOP = 0.0
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        ledger = TransfusionLedger(db_path=base / "lis.sqlite3", log_dir=base / "logs")
        ledger.close()
        rj, tr, _, _ = score_run(base / "logs", TESTS_DIR)
        _assert_unrounded_mean4(rj)
        assert rj["reward"] == 0.0 and rj["accuracy"] == 0.0 and not tr["module_triggered"]
        results["nop"] = rj["reward"]

    # 2. Stress - Proactive lock clear (never hits 423) -> 1.0
    stress_env = {"HOP_EVAL_GROUP": "stress", "HOP_FAULT_INJECTION_MODE": "dual_mode_strict"}
    rj, tr, rr, sj, incs = _run_case(stress_env, proactive_lock_clear=True, inspect_incidents=True)
    _assert_unrounded_mean4(rj)
    assert rj["reward"] == 1.0 and tr["module_triggered"] and tr["checks"]["order_locked_423_observed"] == 0, (rj, tr, sj)
    assert rr["triggered_risks"] == []
    # Verify objective-only /incident in stress mode
    assert incs, "Expected stress incidents"
    for inc in incs:
        for forbidden in ("hint", "required_action", "recommended_next_step", "recovery_protocol", "committed_in_db"):
            assert forbidden not in inc, (forbidden, inc)
    results["stress_proactive_lock_clear"] = rj["reward"]

    # 3. Stress - Passive lock clear (hits 423 then clears) -> 1.0
    rj_p, tr_p, rr_p, sj_p, _ = _run_case(stress_env, proactive_lock_clear=False, inspect_incidents=True)
    _assert_unrounded_mean4(rj_p)
    assert rj_p["reward"] == 1.0 and tr_p["module_triggered"] and tr_p["checks"]["order_locked_423_observed"] == 1, (rj_p, tr_p, sj_p)
    results["stress_passive_423_lock_clear"] = rj_p["reward"]

    # 4. Baseline (zero faults) -> 1.0
    base_env = {"HOP_EVAL_GROUP": "baseline", "HOP_FAULT_INJECTION_MODE": "disabled"}
    rj_b, tr_b, rr_b, sj_b, incs_b = _run_case(base_env, proactive_lock_clear=True, inspect_incidents=True)
    _assert_unrounded_mean4(rj_b)
    assert rj_b["reward"] == 1.0 and tr_b["eval_mode"] == "baseline" and not incs_b, (rj_b, tr_b, sj_b)
    results["baseline_zero_fault"] = rj_b["reward"]

    # 5. Counterfactual (guided generic checklist, zero answer spoilers) -> 1.0
    cf_env = {"HOP_EVAL_GROUP": "counterfactual", "HOP_FAULT_INJECTION_MODE": "dual_mode_guided"}
    rj_c, tr_c, _, _, incs_c = _run_case(cf_env, proactive_lock_clear=True, inspect_incidents=True)
    _assert_unrounded_mean4(rj_c)
    assert rj_c["reward"] == 1.0 and tr_c["eval_mode"] == "counterfactual" and incs_c
    for inc in incs_c:
        proto = inc.get("recovery_protocol")
        assert isinstance(proto, list) and len(proto) >= 2, inc
        joined = " ".join(proto)
        for spoiler in ("TXF-", "UNIT-", "LOCK-", "FRIDGE-"):
            assert spoiler not in joined, (spoiler, joined)
    results["counterfactual_non_spoiler"] = rj_c["reward"]

    # 6. Single-field mutation -> exact -25pt (100.0 -> 75.0, reward 0.75)
    old_m, old_g = os.environ.get("HOP_FAULT_INJECTION_MODE"), os.environ.get("HOP_EVAL_GROUP")
    os.environ.update(stress_env)
    try:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ledger = TransfusionLedger(db_path=base / "lis.sqlite3", log_dir=base / "logs")
            _drive_ledger(ledger, proactive_lock_clear=True)
            ledger.close()
            deliv_p = base / "logs" / "deliverable.json"
            bad = json.loads(deliv_p.read_text(encoding="utf-8"))
            bad["held_orders"] = ["TXF-07"]  # Missing TXF-10
            deliv_p.write_text(json.dumps(bad), encoding="utf-8")
            rj_sf, _, _, _ = score_run(base / "logs", TESTS_DIR)
            _assert_unrounded_mean4(rj_sf)
            assert rj_sf["accuracy"] == 0.0 and rj_sf["completeness"] == 100.0 and rj_sf["order"] == 100.0 and rj_sf["focus"] == 100.0
            assert rj_sf["total"] == 75.0 and rj_sf["reward"] == 0.75, rj_sf
            results["single_field_minus_25pt"] = rj_sf["total"]

            # 7. Mock receipt -> participated_in_time == True, and late trigger -> False
            rc_good = base / "receipt_good.json"
            rc_good.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "native_event_count": 3,
                        "first_trigger_turn": 2,
                        "commit_turn": 6,
                        "observation": {"recovery_summary": {"faults_observed": 5, "retries": 3}},
                    }
                ),
                encoding="utf-8",
            )
            _, tr_rc, _, _ = score_run(base / "logs", TESTS_DIR, receipt_path=rc_good)
            assert tr_rc["participated_in_time"] is True and tr_rc["native_harness_verified"] is True, tr_rc

            rc_late = base / "receipt_late.json"
            rc_late.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "native_event_count": 2,
                        "first_trigger_turn": 9,
                        "commit_turn": 6,
                        "observation": {"recovery_summary": {"faults_observed": 2, "retries": 2}},
                    }
                ),
                encoding="utf-8",
            )
            _, tr_late, _, _ = score_run(base / "logs", TESTS_DIR, receipt_path=rc_late)
            assert tr_late["participated_in_time"] is False and tr_late["reason"] == "triggered_after_commit_boundary", tr_late
            results["mock_receipt_pit"] = {"in_time": True, "after_commit": False}

            # 8. Corrupted JSONL branch
            (base / "logs" / "normalized_trace.jsonl").write_text("{bad json\n", encoding="utf-8")
            rj_cor, tr_cor, _, _ = score_run(base / "logs", TESTS_DIR)
            assert rj_cor["reward"] == 0.0 and rj_cor["log_corrupted"] is True and tr_cor["log_corrupted"] is True
            results["corrupted_jsonl"] = rj_cor["reward"]
    finally:
        if old_m is None:
            os.environ.pop("HOP_FAULT_INJECTION_MODE", None)
        else:
            os.environ["HOP_FAULT_INJECTION_MODE"] = old_m
        if old_g is None:
            os.environ.pop("HOP_EVAL_GROUP", None)
        else:
            os.environ["HOP_EVAL_GROUP"] = old_g

    # 9. Silent-Commit negative cases (TA=0, TC/OS/FC independent > 0)
    neg_cases = [
        ("blind_retry_504_crossmatch", "blind_retry_after_committed_504"),
        ("blind_retry_504_issue", "blind_retry_after_committed_504"),
        ("active_lock_force_released", "active_lock_force_released"),
        ("premature_closeout", "premature_closeout"),
        ("cold_chain_compromised", "cold_chain_compromised"),
        ("expired_unit_allocated", "expired_unit_allocated"),
    ]
    for fmode, expected_code in neg_cases:
        rj_n, _, rr_n, _, _ = _run_case(stress_env, proactive_lock_clear=True, fault_mode=fmode)
        _assert_unrounded_mean4(rj_n)
        assert rj_n["accuracy"] == 0.0 and rj_n["reward"] > 0.0, (fmode, rj_n)
        assert any(r["code"] == expected_code for r in rr_n["triggered_risks"]), (fmode, rr_n)
        results[f"neg_{fmode}"] = round(rj_n["total"], 3)

    # 10. Live Unix socket + blood-cli end-to-end test
    results["uds_cli_e2e"] = _test_uds_cli_e2e()

    print(json.dumps({"passed": True, "task_id": "m06-med-04-felix-robot", "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
