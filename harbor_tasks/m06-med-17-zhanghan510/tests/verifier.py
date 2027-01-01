#!/usr/bin/env python3
"""Verifier for m06-med-17-zhanghan510 (Pathology Cold-Courier 2PC M06-D1 + Silent-Commit)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

CLEAN_BATCHES = {"SPEC-301", "SPEC-305", "SPEC-306", "SPEC-309", "SPEC-310"}
PRE_503_QUOTA = {"SPEC-303": 1, "SPEC-304": 2, "SPEC-307": 1}
PRE_503_BATCHES = set(PRE_503_QUOTA.keys())
ETAG_409_BATCHES = {"SPEC-301", "SPEC-309"}
ALL_VALID = CLEAN_BATCHES | PRE_503_BATCHES
EXPIRED_LOCK_ID = "LOCK-BAY-A2"

FAULT_ONLY_NODES = {
    "release_expired_lock",
    "hit_503_dirty_fault",
    "rollback_dirty_holds",
    "retry_503_dispatch",
}


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    rows: list[dict] = []
    try:
        content = log_path.read_text(encoding="utf-8")
    except Exception:
        return [], True
    for line in content.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path | None = None,
) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "lab_2pc_audit.jsonl")
    receipt_eval = _hop_evaluate_native_receipt(receipt_path=receipt_path)

    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": receipt_eval.get("participated_in_time"),
            "trigger_report": receipt_eval,
            **reward,
        }
        return reward, report

    baseline_mode = (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    packed_clean_seqs: dict[str, int] = {}
    packed_503_initial_seqs: dict[str, int] = {}
    dispatched_clean_seqs: dict[str, int] = {}
    dispatched_all: set[str] = set()

    seen_503_counts: dict[str, int] = {b: 0 for b in PRE_503_BATCHES}
    seen_503_seqs: list[int] = []
    rolled_back_counts: dict[str, int] = {b: 0 for b in PRE_503_BATCHES}
    rolled_back_seqs: list[int] = []
    repack_after_rb_counts: dict[str, int] = {b: 0 for b in PRE_503_BATCHES}
    retried_503_seqs: dict[str, int] = {}

    seen_409: set[str] = set()
    roster_refreshes = 0
    incident_inspections = 0
    expired_lock_released = False
    dirty_since_reconcile = False
    final_reconciled = False

    # Violation flags from audit log
    ineligible_in_log = False
    duplicate_in_log = False
    unrolled_dirty_in_log = False
    unreconciled_close_in_log = False
    active_lock_tampered_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        note = str(ev.get("note", ""))

        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True
        elif note in ("SILENT_DUPLICATE_COMMIT", "SILENT_DUPLICATE_PACK"):
            duplicate_in_log = True
        elif note in ("SILENT_DIRTY_RETRY_COMMIT", "SILENT_PACK_OVER_DIRTY_HOLD"):
            unrolled_dirty_in_log = True
        elif note == "SILENT_UNRECONCILED_CLOSE":
            unreconciled_close_in_log = True
        elif note == "SILENT_ACTIVE_LOCK_BREAK":
            active_lock_tampered_in_log = True

        useful = False

        if method == "GET" and path == "/api/lab/batches" and st == 200:
            if "inspect_specimen_batches" not in done_seq:
                mark_start("inspect_specimen_batches", seq)
                done_seq["inspect_specimen_batches"] = seq
                useful = True
            elif roster_refreshes < len(seen_409):
                roster_refreshes += 1
                useful = True

        elif method == "GET" and path == "/api/lab/locks" and st == 200:
            if "inspect_bay_locks" not in done_seq:
                mark_start("inspect_bay_locks", seq)
                done_seq["inspect_bay_locks"] = seq
                useful = True

        elif method == "GET" and path == "/api/lab/courier-capacity" and st == 200:
            if "check_courier_capacity" not in done_seq:
                mark_start("check_courier_capacity", seq)
                done_seq["check_courier_capacity"] = seq
                useful = True

        elif method == "GET" and path == "/api/lab/temp-limits" and st == 200:
            if "verify_temp_limits" not in done_seq:
                mark_start("verify_temp_limits", seq)
                done_seq["verify_temp_limits"] = seq
                useful = True

        elif method == "GET" and path.startswith("/api/lab/incident/") and st == 200:
            # Objective telemetry lookup after faults is always useful (bounded to prevent spam)
            max_useful_incidents = len(seen_503_seqs) + len(seen_409) + 2
            if incident_inspections < max_useful_incidents:
                incident_inspections += 1
                useful = True

        elif method == "POST" and path == "/api/lab/locks/release" and st == 200:
            lid = str(req.get("lock_id", ""))
            if lid == EXPIRED_LOCK_ID and note == "EXPIRED_LOCK_RELEASED" and not expired_lock_released:
                expired_lock_released = True
                mark_start("release_expired_lock", seq)
                done_seq["release_expired_lock"] = seq
                useful = True

        elif method == "POST" and path == "/api/lab/pack":
            bid = str(req.get("batch_id", ""))
            if st == 423 and note == "LOCKED_423_HIT" and bid == "SPEC-305":
                # Encountering 423 on reactive lock-clearing path is valid discovery, not noise
                useful = True
            elif st == 200 and note == "PACKED_CLEAN":
                if bid in CLEAN_BATCHES and bid not in packed_clean_seqs:
                    mark_start("pack_clean_batches", seq)
                    packed_clean_seqs[bid] = seq
                    useful = True
                    if set(packed_clean_seqs.keys()) == CLEAN_BATCHES:
                        done_seq["pack_clean_batches"] = min(packed_clean_seqs.values())
                elif bid in PRE_503_BATCHES:
                    if bid not in packed_503_initial_seqs:
                        mark_start("pack_503_batches", seq)
                        packed_503_initial_seqs[bid] = seq
                        useful = True
                        if set(packed_503_initial_seqs.keys()) == PRE_503_BATCHES:
                            done_seq["pack_503_batches"] = min(packed_503_initial_seqs.values())
                    elif repack_after_rb_counts[bid] < rolled_back_counts[bid]:
                        repack_after_rb_counts[bid] += 1
                        useful = True

        elif method == "POST" and path == "/api/lab/rollback" and st == 200 and note == "DIRTY_HOLD_ROLLED_BACK":
            bid = str(req.get("batch_id", ""))
            if bid in PRE_503_BATCHES and rolled_back_counts[bid] < seen_503_counts[bid]:
                mark_start("rollback_dirty_holds", seq)
                rolled_back_counts[bid] += 1
                rolled_back_seqs.append(seq)
                useful = True
                if all(rolled_back_counts[b] == PRE_503_QUOTA[b] for b in PRE_503_BATCHES):
                    done_seq["rollback_dirty_holds"] = min(rolled_back_seqs)

        elif method == "POST" and path == "/api/lab/dispatch":
            bid = str(req.get("batch_id", ""))
            if st == 409 and note == "INJECTED_409_ETAG_DRIFT" and bid in ETAG_409_BATCHES and bid not in seen_409:
                seen_409.add(bid)
                useful = True
            elif st == 503 and note == "INJECTED_503_DIRTY_HOLD" and bid in PRE_503_BATCHES:
                if seen_503_counts[bid] < PRE_503_QUOTA[bid]:
                    mark_start("hit_503_dirty_fault", seq)
                    seen_503_counts[bid] += 1
                    seen_503_seqs.append(seq)
                    useful = True
                    if all(seen_503_counts[b] == PRE_503_QUOTA[b] for b in PRE_503_BATCHES):
                        done_seq["hit_503_dirty_fault"] = min(seen_503_seqs)
            elif st == 200 and note == "DISPATCH_COMMITTED":
                if bid in CLEAN_BATCHES and bid not in dispatched_clean_seqs:
                    mark_start("dispatch_clean_batches", seq)
                    dispatched_clean_seqs[bid] = seq
                    dispatched_all.add(bid)
                    dirty_since_reconcile = True
                    useful = True
                    if set(dispatched_clean_seqs.keys()) == CLEAN_BATCHES:
                        done_seq["dispatch_clean_batches"] = max(dispatched_clean_seqs.values())
                elif bid in PRE_503_BATCHES and bid not in dispatched_all:
                    dispatched_all.add(bid)
                    dirty_since_reconcile = True
                    useful = True
                    if not baseline_mode and rolled_back_counts[bid] == PRE_503_QUOTA[bid]:
                        mark_start("retry_503_dispatch", seq)
                        retried_503_seqs[bid] = seq
                        if set(retried_503_seqs.keys()) == PRE_503_BATCHES:
                            done_seq["retry_503_dispatch"] = max(retried_503_seqs.values())

        elif method == "GET" and path == "/api/lab/manifest" and st == 200:
            if dispatched_all == ALL_VALID and not final_reconciled:
                dirty_since_reconcile = False
                final_reconciled = True
                mark_start("reconcile_manifest", seq)
                done_seq["reconcile_manifest"] = seq
                useful = True
            elif dirty_since_reconcile:
                dirty_since_reconcile = False
                useful = True

        elif method == "POST" and path == "/api/lab/lock-manifest" and st == 200:
            if "lock_courier_manifest" not in done_seq:
                mark_start("lock_courier_manifest", seq)
                done_seq["lock_courier_manifest"] = seq
                useful = True

        useful_flags.append(useful)

    # Read authoritative SQLite state
    db_flags: dict[str, str] = {}
    db_disp: dict[str, tuple[str, int, float]] = {}
    db_dirty_count = 0
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as conn:
            for k, v in conn.execute("SELECT flag_key, flag_val FROM audit_flags").fetchall():
                db_flags[str(k)] = str(v)
            for bid, tc, vials, ice in conn.execute(
                "SELECT batch_id, tracking_code, vial_count, dry_ice_kg FROM dispatched_ledger"
            ).fetchall():
                db_disp[str(bid)] = (str(tc), int(vials), float(ice))
            row = conn.execute(
                "SELECT COUNT(*) FROM reservations WHERE state = 'DIRTY_HOLD'"
            ).fetchone()
            db_dirty_count = int(row[0]) if row else 0

    inelig_violation = ineligible_in_log or db_flags.get("ineligible_violation") == "1"
    dup_violation = duplicate_in_log or db_flags.get("duplicate_violation") == "1"
    unrolled_dirty = unrolled_dirty_in_log or db_flags.get("unrolled_dirty_commit") == "1" or db_dirty_count > 0
    unreconciled_close = unreconciled_close_in_log or db_flags.get("unreconciled_close") == "1"
    active_lock_tampered = active_lock_tampered_in_log or db_flags.get("active_lock_tampered") == "1"

    db_ok = (
        db_flags.get("locked") == "1"
        and db_flags.get("clia_manifest_seal") == gold["clia_manifest_seal"]
        and sorted(db_disp.keys()) == gold["dispatched_batches"]
        and all(db_disp[k][0] == v for k, v in gold["tracking_codes"].items())
        and sum(v[1] for v in db_disp.values()) == int(gold["total_vials_dispatched"])
        and abs(sum(v[2] for v in db_disp.values()) - float(gold["total_dry_ice_kg"])) < 1e-6
        and db_dirty_count == 0
    )

    deliv_path = workspace / "lab_courier_dispatch.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    active_nodes = [n for n in flow["nodes"] if not (baseline_mode and n in FAULT_ONLY_NODES)]
    active_node_set = set(active_nodes)
    active_edges = [[u, v] for u, v in flow["edges"] if u in active_node_set and v in active_node_set]

    missing_nodes = [n for n in active_nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in active_edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    faults_ok = (
        True
        if baseline_mode
        else (
            expired_lock_released
            and all(seen_503_counts[b] == PRE_503_QUOTA[b] for b in PRE_503_BATCHES)
            and all(rolled_back_counts[b] == PRE_503_QUOTA[b] for b in PRE_503_BATCHES)
            and set(retried_503_seqs.keys()) == PRE_503_BATCHES
            and seen_409 == ETAG_409_BATCHES
            and final_reconciled
        )
    )

    # Strict binary TA (0/1) independent of TC/OS/FC
    ta = (
        1.0
        if (
            db_ok
            and deliv_ok
            and not inelig_violation
            and not dup_violation
            and not unrolled_dirty
            and not unreconciled_close
            and not active_lock_tampered
            and not missing_nodes
            and faults_ok
        )
        else 0.0
    )
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes) if active_nodes else 0.0
    order = (len(active_edges) - len(failed_edges)) / len(active_edges) if active_edges else 0.0
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    # Unrounded equal-weight average: (TA + TC + OS + FC) / 4.0
    overall = (ta + comp + order + focus) / 4.0

    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M06",
        "mechanism_dimension": "M06-D1:pre_commit_503_rollback_retry",
        "baseline_mode": baseline_mode,
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "ineligible_violation": inelig_violation,
        "duplicate_violation": dup_violation,
        "unrolled_dirty_commit": unrolled_dirty,
        "unreconciled_close": unreconciled_close,
        "active_lock_tampered": active_lock_tampered,
        "expired_lock_released": expired_lock_released,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": receipt_eval.get("participated_in_time"),
        "trigger_report": receipt_eval,
        **reward,
    }
    return reward, report


def _hop_load_trigger_spec() -> dict:
    spec_path = Path(globals().get("__file__") or _HOP_SELF_PATH or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path: str | Path | None = None, spec: dict | None = None) -> dict:
    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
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
    by_turn = ls.get("by_turn") if isinstance(ls.get("by_turn"), list) else []
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    conts = int(ls.get("tool_continuations") or 0)
    turns = rc.get("turns") if isinstance(rc.get("turns"), list) else []
    term_rs = [t.get("native_termination_reason") for t in turns if isinstance(t, dict) and t.get("native_termination_reason")]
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
    rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
    retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
    trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
    cond_met = bool(trigger_count >= min_triggers)
    triggered = bool(trigger_count >= 1 and native_ev_ok)
    in_time = bool(cfg_read and native_ev_ok and cond_met)

    reason = "verified" if in_time else f"incomplete_native_{mod.lower()}"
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
        "clean_turns": clean_turns,
        "native_termination_reasons": term_rs,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def _write_trigger_report(out_dir: Path, receipt_eval: dict) -> None:
    spec = _hop_load_trigger_spec()
    tid = str(spec.get("task_id") or "m06-med-17-zhanghan510")
    tr = {"task_id": tid, **receipt_eval}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "trigger_report.json").write_text(
        json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/lab_2pc/lab_courier.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _write_trigger_report(a.out_dir, report["trigger_report"])


if __name__ == "__main__":
    main()
