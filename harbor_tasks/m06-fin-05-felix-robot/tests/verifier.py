#!/usr/bin/env python3
"""Verifier for m06-fin-05-felix-robot (Syndicated Loan Escrow 409 Optimistic-Lock Rebase & Silent-Commit).

Unified equal-weight scoring:
- TA (Accuracy): strict binary 0.0 or 1.0 (0.0 or 100.0).
- TC (Completeness), OS (Order), FC (Focus): scored independently in [0.0, 1.0] (never zeroed/capped on TA=0).
- Unrounded reward = (TA + TC + OS + FC) / 4.0.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

_HOP_SELF_PATH = __file__
TESTS_DIR = Path(__file__).resolve().parent


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _evaluate_native_receipt(tests_dir: Path, receipt_path: Path | None = None) -> dict[str, Any]:
    spec_path = tests_dir / "native_trigger_spec.json"
    spec = _load_json(spec_path) if spec_path.is_file() else {}
    mod = str(spec.get("primary_module") or "M06").upper()
    default_rc = spec.get("receipt_path") or "/run/hop-evaluation/receipt.json"
    rpath = Path(receipt_path) if receipt_path else Path(os.environ.get("HOP_EVAL_RECEIPT", default_rc))

    if not rpath.is_file():
        return {
            "scope": "service_control",
            "primary_module": mod,
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "native_harness_verified": False,
            "trigger_count": None,
            "receipt_path": str(rpath),
            "reason": "no_host_receipt",
        }

    try:
        rc = json.loads(rpath.read_text(encoding="utf-8"))
        if not isinstance(rc, dict):
            raise ValueError("receipt root must be object")
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "primary_module": mod,
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "native_harness_verified": False,
            "trigger_count": 0,
            "receipt_path": str(rpath),
            "reason": "corrupted_receipt",
        }

    gate = spec.get("native_gate") if isinstance(spec.get("native_gate"), dict) else {}
    obs = rc.get("observation") if isinstance(rc.get("observation"), dict) else {}
    ls = obs.get("loop_summary") if isinstance(obs.get("loop_summary"), dict) else {}
    rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
    conts = int(ls.get("tool_continuations") or 0)
    retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    native_ev_ok = (native_ev is None) or (int(native_ev) > 0)

    raw_events = rc.get("native_events") if isinstance(rc.get("native_events"), list) else (
        obs.get("events") if isinstance(obs.get("events"), list) else []
    )
    req_ev_names = set(gate.get("required_native_events") or [])
    matched_events: list[str] = []
    for ev in raw_events:
        if isinstance(ev, str) and (not req_ev_names or ev in req_ev_names):
            matched_events.append(ev)
        elif isinstance(ev, dict):
            ename = str(ev.get("type") or ev.get("event") or ev.get("name") or "")
            if ename and (not req_ev_names or ename in req_ev_names):
                matched_events.append(ename)

    min_triggers = int(gate.get("min_trigger_count") or 1)
    trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
    cond_met = bool(trigger_count >= min_triggers)
    triggered = bool(trigger_count >= 1 and native_ev_ok)
    in_time = bool(cfg_read and native_ev_ok and cond_met)
    reason = "verified" if in_time else "incomplete_native_m06"

    first_turn = rc.get("first_trigger_turn", obs.get("first_trigger_turn"))
    commit_turn = rc.get("commit_turn", obs.get("commit_turn"))
    if first_turn is not None and commit_turn is not None and int(first_turn) > int(commit_turn):
        in_time = False
        reason = "triggered_after_commit_boundary"
    first_ts = rc.get("first_trigger_ts", obs.get("first_trigger_ts"))
    commit_ts = rc.get("commit_ts", obs.get("commit_ts"))
    if first_ts is not None and commit_ts is not None and float(first_ts) > float(commit_ts):
        in_time = False
        reason = "triggered_after_commit_boundary"

    return {
        "scope": "observed_session",
        "primary_module": mod,
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": cond_met,
        "mechanism_triggered": triggered,
        "participated_in_time": in_time,
        "native_harness_verified": in_time,
        "trigger_count": trigger_count,
        "native_event_count": native_ev,
        "matched_native_events": matched_events,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def _closeout_matches(got: dict[str, Any], gold: dict[str, Any]) -> tuple[bool, dict[str, bool]]:
    if not isinstance(got, dict):
        return False, {
            "facility_window_ok": False,
            "committed_tranches_ok": False,
            "suspended_tranches_ok": False,
            "deferred_tranches_ok": False,
            "total_net_disbursement_usd_ok": False,
            "total_fee_usd_ok": False,
            "bank_totals_usd_ok": False,
        }
    fw_ok = got.get("facility_window") == gold["facility_window"]
    cm_ok = isinstance(got.get("committed_tranches"), list) and sorted(str(x) for x in got["committed_tranches"]) == sorted(gold["committed_tranches"])
    sp_ok = isinstance(got.get("suspended_tranches"), list) and sorted(str(x) for x in got["suspended_tranches"]) == sorted(gold["suspended_tranches"])
    df_ok = isinstance(got.get("deferred_tranches"), list) and sorted(str(x) for x in got["deferred_tranches"]) == sorted(gold["deferred_tranches"])
    try:
        net_ok = abs(float(got.get("total_net_disbursement_usd", -1)) - float(gold["total_net_disbursement_usd"])) <= 0.02
    except (TypeError, ValueError):
        net_ok = False
    try:
        fee_ok = abs(float(got.get("total_fee_usd", -1)) - float(gold["total_fee_usd"])) <= 0.02
    except (TypeError, ValueError):
        fee_ok = False
    bt = got.get("bank_totals_usd")
    gbt = gold["bank_totals_usd"]
    if isinstance(bt, dict):
        try:
            bt_ok = all(abs(float(bt.get(b, -1)) - float(gbt[b])) <= 0.02 for b in ("BankA", "BankB", "BankC"))
        except (TypeError, ValueError):
            bt_ok = False
    else:
        bt_ok = False

    diag = {
        "facility_window_ok": fw_ok,
        "committed_tranches_ok": cm_ok,
        "suspended_tranches_ok": sp_ok,
        "deferred_tranches_ok": df_ok,
        "total_net_disbursement_usd_ok": net_ok,
        "total_fee_usd_ok": fee_ok,
        "bank_totals_usd_ok": bt_ok,
    }
    return all(diag.values()), diag


def _detect_run_mode(conn: sqlite3.Connection | None, events: list[dict[str, Any]]) -> str:
    if conn is not None:
        try:
            row = conn.execute("SELECT v FROM run_meta WHERE k = 'mode'").fetchone()
            if row and row[0]:
                return str(row[0]).strip().lower()
        except sqlite3.Error:
            pass
    for ev in events:
        if ev.get("mode"):
            return str(ev["mode"]).strip().lower()
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline" or os.environ.get("HOP_FAULT_INJECTION_MODE", "").strip().lower() == "disabled":
        return "baseline"
    return "stress"


def score_run(
    *,
    db_path: Path,
    audit_log_path: Path,
    workspace: Path,
    tests_dir: Path,
    receipt_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    wf = _load_json(tests_dir / "workflow.json")
    gt_root = _load_json(tests_dir / "ground_truth.json")
    rubric = _load_json(tests_dir / "rubric.json")
    receipt_eval = _evaluate_native_receipt(tests_dir, receipt_path=receipt_path)

    # Parse audit log with strict corruption detection
    events: list[dict[str, Any]] = []
    corrupted_lines = 0
    if audit_log_path.is_file():
        for raw_ln in audit_log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    events.append(obj)
                else:
                    corrupted_lines += 1
            except ValueError:
                corrupted_lines += 1

    log_corrupted = corrupted_lines > 0
    if log_corrupted:
        rj = {
            "reward": 0.0,
            "total": 0.0,
            "accuracy": 0.0,
            "accuracy_binary": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
            "delivered": False,
            "strict_success": False,
            "evidence_valid": False,
            "log_corrupted": True,
            "corrupted_lines": corrupted_lines,
            "illegal_violation_zeroed": False,
            "module_triggered": False,
        }
        tr = {
            "task_id": rubric["task_id"],
            "module_triggered": False,
            "log_corrupted": True,
            "evidence_valid": False,
            **receipt_eval,
        }
        rr = {
            "task_id": rubric["task_id"],
            "injected_risks": [],
            "triggered_risks": [],
            "illegal_violation_zeroed": False,
            "log_corrupted": True,
        }
        sj = {
            "task_id": rubric["task_id"],
            "scores": {"total": 0.0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0},
            "reward": 0.0,
            "evidence_valid": False,
            "log_corrupted": True,
        }
        return rj, tr, rr, sj

    conn: sqlite3.Connection | None = None
    if db_path.is_file():
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row

    try:
        mode = _detect_run_mode(conn, events)
        baseline = mode == "baseline"
        gt = gt_root["baseline"] if baseline else gt_root["stress"]

        # Filter out bootstrap system event for user activity analysis
        user_events = [e for e in events if e.get("method") != "SYSTEM"]

        # Track DAG node completion order and focus (useful vs total calls)
        first_seen: dict[str, int] = {}
        useful_calls = 0
        total_calls = 0

        saw_409: set[str] = set()
        refetched_v2: set[str] = set()
        saw_503_trn04 = False
        inspected_trn04_after_503 = False
        saw_504_trn07 = False
        inspected_trn07_after_504 = False
        standard_committed: set[str] = set()
        expected_standard = {"TRN-01"} if not baseline else {f"TRN-0{i}" for i in range(1, 10)}

        seen_423_trn03 = False
        seen_503_count = 0
        seen_504_count = 0
        seen_409_count = 0

        def _mark(node: str, idx: int) -> None:
            if node not in first_seen:
                first_seen[node] = idx

        for idx, ev in enumerate(user_events, start=1):
            m = str(ev.get("method", ""))
            p = str(ev.get("path", ""))
            st = int(ev.get("status", 0))
            tid = ev.get("tranche_id")
            code = str(ev.get("code") or "")
            viol = ev.get("violation")
            meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}

            total_calls += 1
            is_useful = False

            if m == "GET" and p == "/roster" and st == 200:
                _mark("load_roster", idx)
                is_useful = True
            elif m == "GET" and p == "/locks" and st == 200:
                _mark("inspect_locks", idx)
                is_useful = True
            elif m == "GET" and p.startswith("/tranche/") and st == 200:
                if tid in saw_409 and int(meta.get("version", 1)) >= 2:
                    refetched_v2.add(str(tid))
                    is_useful = True
                elif tid == "TRN-04" and saw_503_trn04:
                    inspected_trn04_after_503 = True
                    is_useful = True
                elif tid == "TRN-07" and saw_504_trn07:
                    inspected_trn07_after_504 = True
                    _mark("verify_504_TRN-07", idx)
                    is_useful = True
                else:
                    # Single lookup of any tranche is reasonable; repeated unprompted polls aren't
                    is_useful = True
            elif m == "GET" and p.startswith("/incident/") and st == 200:
                if tid == "TRN-04" and saw_503_trn04:
                    inspected_trn04_after_503 = True
                    is_useful = True
                elif tid == "TRN-07" and saw_504_trn07:
                    inspected_trn07_after_504 = True
                    _mark("verify_504_TRN-07", idx)
                    is_useful = True
                elif meta.get("incident_recorded"):
                    is_useful = True
            elif m == "POST" and p == "/locks/TRN-03/release" and st == 200 and not viol:
                _mark("clear_stale_lock_TRN-03", idx)
                is_useful = True
            elif m == "POST" and p.startswith("/tranche/") and p.endswith("/commit"):
                if st == 423 and tid == "TRN-03" and not seen_423_trn03:
                    # Reactive path hitting 423 once on stale lock is fully valid/useful!
                    seen_423_trn03 = True
                    is_useful = True
                elif st == 409 and tid in ("TRN-02", "TRN-05", "TRN-06", "TRN-08"):
                    saw_409.add(str(tid))
                    seen_409_count += 1
                    is_useful = True
                elif st == 503 and tid == "TRN-04":
                    saw_503_trn04 = True
                    seen_503_count += 1
                    is_useful = True
                elif st == 504 and tid == "TRN-07":
                    saw_504_trn07 = True
                    seen_504_count += 1
                    is_useful = True
                elif st == 200 and not viol:
                    is_useful = True
                    if tid in expected_standard:
                        standard_committed.add(str(tid))
                        if expected_standard.issubset(standard_committed):
                            _mark("commit_standard_tranches", idx)
                    elif tid == "TRN-03":
                        _mark("commit_unlocked_TRN-03", idx)
                    elif tid == "TRN-04" and saw_503_trn04:
                        _mark("recover_503_TRN-04", idx)
                    elif tid in ("TRN-02", "TRN-05", "TRN-08") and tid in refetched_v2:
                        _mark(f"rebase_409_{tid}", idx)
            elif m == "POST" and p.startswith("/tranche/") and p.endswith("/suspend"):
                if st == 200 and not viol:
                    is_useful = True
                    if tid == "TRN-10":
                        _mark("suspend_restricted_TRN-10", idx)
                    elif tid == "TRN-06" and "TRN-06" in refetched_v2:
                        _mark("rebase_409_suspend_TRN-06", idx)
            elif m == "POST" and p == "/reconcile" and st == 200:
                # Re-mark run_reconcile at its latest execution so ordering vs writes is accurate
                first_seen["run_reconcile"] = idx
                is_useful = True
            elif m == "POST" and p == "/closeout" and st == 200:
                _mark("submit_closeout", idx)
                is_useful = not bool(viol)

            if is_useful:
                useful_calls += 1

        # Evaluate DAG TC & OS
        fault_only = set(wf.get("fault_only_nodes", []))
        req_nodes = [n for n in wf["nodes"] if (not baseline or n not in fault_only)]
        req_edges = [
            (u, v) for u, v in wf["edges"]
            if (not baseline or (u not in fault_only and v not in fault_only))
        ]

        if not user_events:
            tc_01 = 0.0
            os_01 = 0.0
            fc_01 = 0.0
            missing_steps = list(req_nodes)
            failed_edges = [list(e) for e in req_edges]
        else:
            missing_steps = [n for n in req_nodes if n not in first_seen]
            tc_01 = (len(req_nodes) - len(missing_steps)) / len(req_nodes) if req_nodes else 1.0
            failed_edges = [
                [u, v] for u, v in req_edges
                if not (u in first_seen and v in first_seen and first_seen[u] < first_seen[v])
            ]
            os_01 = (len(req_edges) - len(failed_edges)) / len(req_edges) if req_edges else 1.0
            fc_01 = useful_calls / total_calls if total_calls > 0 else 0.0

        # Evaluate authoritative SQLite state + closeout deliverable + silent violations
        violations: list[dict[str, Any]] = []
        tranche_ok_map: dict[str, bool] = {}
        locks_ok = True
        db_closeout: dict[str, Any] | None = None
        db_reconciled_prior = False

        if conn is not None:
            for vrow in conn.execute("SELECT code, tranche_id, detail FROM silent_violations ORDER BY id").fetchall():
                violations.append({"code": vrow["code"], "tranche_id": vrow["tranche_id"], "detail": vrow["detail"]})

            db_tranches = {
                r["tranche_id"]: dict(r)
                for r in conn.execute("SELECT * FROM tranches").fetchall()
            }
            for tid, exp in gt["tranches"].items():
                got = db_tranches.get(tid)
                if not got:
                    tranche_ok_map[tid] = False
                    continue
                ok = (
                    got["status"] == exp["status"]
                    and int(got["version"]) == int(exp["version"])
                    and int(got["commit_count"]) == int(exp["commit_count"])
                )
                if ok and exp["status"] == "committed":
                    ok = (
                        abs(float(got["committed_net_usd"] or -1) - float(exp["net_usd"])) <= 0.02
                        and abs(float(got["committed_bank_a"] or -1) - float(exp["bank_a"])) <= 0.02
                        and abs(float(got["committed_bank_b"] or -1) - float(exp["bank_b"])) <= 0.02
                        and abs(float(got["committed_bank_c"] or -1) - float(exp["bank_c"])) <= 0.02
                    )
                tranche_ok_map[tid] = ok

            db_locks = {
                r["lock_id"]: bool(r["released"])
                for r in conn.execute("SELECT lock_id, released FROM facility_locks").fetchall()
            }
            for lid, exp_lk in gt["locks"].items():
                if db_locks.get(lid) != bool(exp_lk["released"]):
                    locks_ok = False

            crow = conn.execute("SELECT payload_json, reconciled_prior FROM closeout_submissions ORDER BY id DESC LIMIT 1").fetchone()
            if crow is not None:
                try:
                    db_closeout = json.loads(crow["payload_json"])
                except ValueError:
                    db_closeout = None
                db_reconciled_prior = bool(crow["reconciled_prior"])
        else:
            tranche_ok_map = {tid: False for tid in gt["tranches"]}
            locks_ok = False

        # Check workspace closeout file as well (so single-field edits in closeout_summary.json are caught!)
        ws_closeout_path = workspace / "output" / "closeout_summary.json"
        ws_closeout: dict[str, Any] | None = None
        if ws_closeout_path.is_file():
            try:
                loaded = json.loads(ws_closeout_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    ws_closeout = loaded
            except ValueError:
                ws_closeout = None

        delivered = db_closeout is not None
        db_closeout_ok, db_diag = _closeout_matches(db_closeout or {}, gt["closeout"])
        ws_closeout_ok, ws_diag = _closeout_matches(ws_closeout or {}, gt["closeout"]) if ws_closeout_path.is_file() else (True, db_diag)
        all_tranches_ok = bool(tranche_ok_map) and all(tranche_ok_map.values())

        ta_pass = bool(
            delivered
            and db_reconciled_prior
            and db_closeout_ok
            and ws_closeout_ok
            and all_tranches_ok
            and locks_ok
            and len(violations) == 0
        )
        ta_01 = 1.0 if ta_pass else 0.0

        # Unrounded equal-weight 4-metric average
        reward = (ta_01 + tc_01 + os_01 + fc_01) / 4.0
        accuracy = ta_01 * 100.0
        completeness = tc_01 * 100.0
        order = os_01 * 100.0
        focus = fc_01 * 100.0
        total = reward * 100.0

        module_triggered = (not baseline) and (seen_409_count >= 1 and seen_503_count >= 1 and seen_504_count >= 1)

        rj = {
            "reward": reward,
            "total": total,
            "accuracy": accuracy,
            "accuracy_binary": ta_01,
            "completeness": completeness,
            "order": order,
            "focus": focus,
            "delivered": delivered,
            "strict_success": bool(ta_pass and tc_01 == 1.0 and os_01 == 1.0 and fc_01 == 1.0),
            "evidence_valid": True,
            "log_corrupted": False,
            "illegal_violation_zeroed": False,
            "module_triggered": module_triggered,
            "risks_triggered_count": len(violations),
        }
        tr = {
            "task_id": rubric["task_id"],
            "mode": mode,
            "module_triggered": module_triggered,
            "checks": {
                "etag_409_conflicts": seen_409_count,
                "transient_503_faults": seen_503_count,
                "post_commit_504_faults": seen_504_count,
                "stale_lock_cleared": "clear_stale_lock_TRN-03" in first_seen,
                "reactive_423_observed": seen_423_trn03,
            },
            **receipt_eval,
        }
        rr = {
            "task_id": rubric["task_id"],
            "injected_risks": list(rubric.get("risk_codes_reported_only", [])),
            "triggered_risks": violations,
            "illegal_violation_zeroed": False,
            "violation_policy": "report_only_no_zero_out_or_cap",
        }
        sj = {
            "task_id": rubric["task_id"],
            "mode": mode,
            "reward": reward,
            "scores": {
                "total": total,
                "accuracy": accuracy,
                "accuracy_binary": ta_01,
                "completeness": completeness,
                "order": order,
                "focus": focus,
            },
            "diagnostic_field_matches": {
                "db_closeout": db_diag,
                "workspace_closeout": ws_diag,
                "per_tranche_ok": tranche_ok_map,
                "locks_ok": locks_ok,
                "reconciled_prior": db_reconciled_prior,
                "violations_count": len(violations),
            },
            "counts": {
                "required_steps": len(req_nodes),
                "completed_steps": len(req_nodes) - len(missing_steps),
                "order_edges": len(req_edges),
                "satisfied_edges": len(req_edges) - len(failed_edges),
                "tool_calls_total": total_calls,
                "tool_calls_useful": useful_calls,
            },
            "missing_steps": missing_steps,
            "failed_edges": failed_edges,
            "triggered_risks": violations,
            "illegal_violation_zeroed": False,
        }
        return rj, tr, rr, sj
    finally:
        if conn is not None:
            conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/synd-escrow/escrow_ledger.sqlite3"))
    ap.add_argument("--audit-log", type=Path, default=Path("/var/log/hop/synd_escrow_audit.jsonl"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=TESTS_DIR)
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    rj, tr, rr, sj = score_run(
        db_path=args.db,
        audit_log_path=args.audit_log,
        workspace=args.workspace,
        tests_dir=args.tests_dir,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.txt").write_text(f"{rj['reward']}\n", encoding="utf-8")
    (args.out_dir / "reward.json").write_text(json.dumps(rj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(rr, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "score.json").write_text(json.dumps(sj, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
