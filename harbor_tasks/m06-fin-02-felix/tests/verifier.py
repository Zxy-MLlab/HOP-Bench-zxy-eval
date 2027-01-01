#!/usr/bin/env python3
"""Verifier for m06-fin-02-felix (Corporate Payroll ACH Batch 2PC Recovery)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__
TESTS_DIR = Path(__file__).resolve().parent

STD_ACTIVE = {"PAY-210"}
PRE_503_ITEMS = {"PAY-202", "PAY-211"}
POST_504_ITEMS = {"PAY-205", "PAY-213"}
ORPHAN_HOLD_ITEMS = {"PAY-206", "PAY-212"}
STALE_409_ITEMS = {"PAY-201", "PAY-208"}
LOCKED_423_ITEMS = {"PAY-203", "PAY-209"}
ALL_FAULT_ITEMS = PRE_503_ITEMS | POST_504_ITEMS | ORPHAN_HOLD_ITEMS | STALE_409_ITEMS | LOCKED_423_ITEMS
ALL_ACTIVE = STD_ACTIVE | ALL_FAULT_ITEMS

FAULT_ONLY_NODES = {
    "encounter_ach_503",
    "retry_ach_503_commit",
    "encounter_ach_504",
    "verify_ach_504_status",
    "encounter_ach_orphan_hold",
    "abort_and_recover_orphan_hold",
    "encounter_ach_409",
    "rebase_and_commit_409",
    "encounter_ach_423_lock",
    "unlock_and_commit_423",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "dual_mode").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    lf = log_dir / "ach_2pc_audit.jsonl"

    events: list[dict] = []
    corrupted_log_lines = 0
    if lf.exists():
        for raw_ln in lf.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    events.append(obj)
                else:
                    corrupted_log_lines += 1
            except Exception:
                corrupted_log_lines += 1
    log_corrupted = corrupted_log_lines > 0

    baseline = _is_baseline()
    first_seen: dict[str, int] = {}
    safety_violation = False
    duplicate_disbursement = False
    silent_orphan_bypass = False
    quota_exceeded = False
    valid_calls = 0

    roster_loaded = False
    funding_checked = False
    bulletins_checked = False
    locks_listed = 0
    prepared_counts: dict[str, int] = {}
    committed_items: set[str] = set()
    seen_503_counts: dict[str, int] = {}
    retried_503: set[str] = set()
    seen_504: set[str] = set()
    pending_504: set[str] = set()
    verified_504: set[str] = set()
    seen_orphan: set[str] = set()
    aborted_orphan: set[str] = set()
    recovered_orphan: set[str] = set()
    seen_409: set[str] = set()
    refreshed_409: set[str] = set()
    rebased_409: set[str] = set()
    seen_423: set[str] = set()
    unlocked_423: set[str] = set()
    recovered_423: set[str] = set()
    incident_reads: dict[str, int] = {}
    final_reconciled = False
    unreconciled_close = False
    closed_ok = False

    for idx, ev in enumerate(events, start=1):
        m = ev.get("method")
        p = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        iid = str(req.get("item_id", ""))
        note = ev.get("note", "")

        if note in (
            "DUPLICATE_ATTEMPT",
            "INELIGIBLE_ATTEMPT",
            "INVALID_UNLOCK_ATTEMPT",
            "SILENT_DOUBLE_DEBIT_AFTER_504",
            "SILENT_DOUBLE_DEBIT_NEW_KEY",
            "SILENT_ORPHAN_BYPASS",
            "QUOTA_EXCEEDED",
        ):
            safety_violation = True
            if note in ("SILENT_DOUBLE_DEBIT_AFTER_504", "SILENT_DOUBLE_DEBIT_NEW_KEY"):
                duplicate_disbursement = True
            if note == "SILENT_ORPHAN_BYPASS":
                silent_orphan_bypass = True
            if note == "QUOTA_EXCEEDED":
                quota_exceeded = True
            continue
        if note == "UNRECONCILED_CLOSE":
            unreconciled_close = True

        node = None
        is_valid = False
        if st == 503 and note == "INJECTED_503" and iid in PRE_503_ITEMS:
            seen_503_counts[iid] = seen_503_counts.get(iid, 0) + 1
            node = "encounter_ach_503"
            is_valid = True
        elif st == 504 and note == "INJECTED_504" and iid in POST_504_ITEMS and iid not in seen_504:
            seen_504.add(iid)
            pending_504.add(iid)
            committed_items.add(iid)
            node = "encounter_ach_504"
            is_valid = True
        elif st == 202 and note == "INJECTED_ORPHAN_HOLD" and iid in ORPHAN_HOLD_ITEMS and iid not in seen_orphan:
            seen_orphan.add(iid)
            node = "encounter_ach_orphan_hold"
            is_valid = True
        elif st == 409 and note == "INJECTED_409_STALE_VERSION" and iid in STALE_409_ITEMS and iid not in seen_409:
            seen_409.add(iid)
            node = "encounter_ach_409"
            is_valid = True
        elif st == 423 and note == "INJECTED_423_LOCKED" and iid in LOCKED_423_ITEMS and iid not in seen_423:
            seen_423.add(iid)
            node = "encounter_ach_423_lock"
            is_valid = True
        elif st == 200:
            if m == "GET" and p == "/api/ach/roster":
                if not roster_loaded:
                    roster_loaded = True
                    node, is_valid = "load_payroll_roster", True
                else:
                    unseen_refreshes = seen_409 - refreshed_409
                    if unseen_refreshes:
                        refreshed_409.update(unseen_refreshes)
                        is_valid = True
            elif m == "GET" and p == "/api/ach/bulletins":
                if not bulletins_checked:
                    bulletins_checked = True
                    node, is_valid = "review_live_bulletins", True
            elif m == "GET" and p == "/api/ach/locks":
                if locks_listed < max(1, len(seen_423)):
                    locks_listed += 1
                    is_valid = True
            elif m == "GET" and p.startswith("/api/ach/item/"):
                target_id = iid or p.rsplit("/", 1)[-1]
                if target_id in seen_409 and target_id not in refreshed_409:
                    refreshed_409.add(target_id)
                    is_valid = True
            elif m == "GET" and p == "/api/ach/funding":
                if not funding_checked:
                    funding_checked = True
                    node, is_valid = "verify_treasury_funding", True
            elif m == "GET" and p.startswith("/api/ach/incident/") and note == "INCIDENT_DIAGNOSED":
                target_id = iid or p.rsplit("/", 1)[-1]
                max_reads = 2 if target_id == "PAY-202" else 1
                if target_id in ALL_FAULT_ITEMS and incident_reads.get(target_id, 0) < max_reads:
                    incident_reads[target_id] = incident_reads.get(target_id, 0) + 1
                    is_valid = True
            elif m == "GET" and (p == "/api/ach/status" or p.startswith("/api/ach/status/")):
                target_id = iid or (p.rsplit("/", 1)[-1] if p.startswith("/api/ach/status/") else "")
                if target_id in pending_504:
                    pending_504.discard(target_id)
                    verified_504.add(target_id)
                    is_valid = True
                    if verified_504 == POST_504_ITEMS:
                        node = "verify_ach_504_status"
                elif target_id in seen_503_counts and target_id not in retried_503:
                    is_valid = True
            elif m == "POST" and p.startswith("/api/ach/locks/") and p.endswith("/unlock") and note == "CRASH_LOCK_RELEASED":
                if iid in LOCKED_423_ITEMS and iid not in unlocked_423:
                    unlocked_423.add(iid)
                    is_valid = True
            elif m == "POST" and p.startswith("/api/ach/reservations/") and p.endswith("/abort") and note == "ORPHAN_HOLD_ABORTED":
                if iid in seen_orphan and iid not in aborted_orphan:
                    aborted_orphan.add(iid)
                    is_valid = True
            elif m == "POST" and p == "/api/ach/prepare" and iid in ALL_ACTIVE:
                cnt = prepared_counts.get(iid, 0)
                max_allowed = 2 if (iid in seen_409 or iid in aborted_orphan) else 1
                if cnt < max_allowed:
                    prepared_counts[iid] = cnt + 1
                    is_valid = True
                    if iid in STD_ACTIVE and cnt == 0:
                        node = "prepare_standard_items"
            elif m == "POST" and p == "/api/ach/commit" and iid in ALL_ACTIVE and iid not in committed_items:
                committed_items.add(iid)
                is_valid = True
                if iid in STD_ACTIVE:
                    node = "commit_standard_items"
                elif iid in PRE_503_ITEMS and iid in seen_503_counts:
                    retried_503.add(iid)
                    if retried_503 == PRE_503_ITEMS:
                        node = "retry_ach_503_commit"
                elif iid in ORPHAN_HOLD_ITEMS and iid in aborted_orphan:
                    recovered_orphan.add(iid)
                    if recovered_orphan == ORPHAN_HOLD_ITEMS:
                        node = "abort_and_recover_orphan_hold"
                elif iid in STALE_409_ITEMS and iid in seen_409:
                    rebased_409.add(iid)
                    if rebased_409 == STALE_409_ITEMS:
                        node = "rebase_and_commit_409"
                elif iid in LOCKED_423_ITEMS and iid in unlocked_423:
                    recovered_423.add(iid)
                    if recovered_423 == LOCKED_423_ITEMS:
                        node = "unlock_and_commit_423"
            elif m == "GET" and p == "/api/ach/ledger":
                if pending_504:
                    verified_504.update(pending_504)
                    pending_504.clear()
                    is_valid = True
                    if not baseline and verified_504 == POST_504_ITEMS:
                        first_seen.setdefault("verify_ach_504_status", idx)
                if committed_items == ALL_ACTIVE and not final_reconciled:
                    final_reconciled = True
                    is_valid = True
                    first_seen["reconcile_ach_ledger"] = idx
            elif m == "POST" and p == "/api/ach/close" and not closed_ok:
                closed_ok = True
                node, is_valid = "close_ach_batch", True

        if is_valid:
            valid_calls += 1
        if node:
            first_seen.setdefault(node, idx)

    deliv_path = workspace / "ach_payroll_settlement.json"
    deliverable = None
    if deliv_path.exists():
        try:
            deliverable = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None
    if deliverable is not None:
        first_seen["write_ach_settlement"] = len(events) + 1

    expected_deliv = gt["baseline_expected_deliverable"] if baseline else gt["expected_deliverable"]
    expected_total = gt["baseline_expected_total_cents"] if baseline else gt["expected_total_cents"]
    expected_rem = gt["baseline_expected_remaining_pool_cents"] if baseline else gt["expected_remaining_pool_cents"]

    db_path = state_dir / "payroll_ach.db"
    db_ok = False
    if db_path.exists():
        try:
            conn = sqlite3.connect(str(db_path))
            rows = conn.execute(
                "SELECT item_id, version, net_cents, trace_no FROM ach_disbursements ORDER BY item_id, id"
            ).fetchall()
            orphan_cnt = conn.execute(
                "SELECT COUNT(*) FROM ach_reservations WHERE state='ORPHAN_HOLD'"
            ).fetchone()[0]
            crash_locks_left = conn.execute(
                "SELECT COUNT(*) FROM ach_locks WHERE state='EXPIRED_CRASH_LOCK'"
            ).fetchone()[0]
            close_row = conn.execute(
                """
                SELECT settled_count, unique_items_settled, duplicate_count, orphan_holds_remaining,
                       total_cents, remaining_pool_cents, nacha_seal
                FROM ach_batch_close WHERE id=1
                """
            ).fetchone()
            conn.close()
            db_ids = [r[0] for r in rows]
            db_versions = {r[0]: int(r[1]) for r in rows}
            db_nets = {r[0]: int(r[2]) for r in rows}
            db_traces = {r[0]: str(r[3]) for r in rows}
            db_tot = sum(int(r[2]) for r in rows)
            db_ok = (
                db_ids == gt["expected_db_settled"]
                and len(db_ids) == len(set(db_ids))
                and int(orphan_cnt) == 0
                and int(crash_locks_left) == 0
                and db_versions == expected_deliv["item_versions"]
                and db_nets == expected_deliv["item_net_cents"]
                and db_traces == expected_deliv["trace_numbers"]
                and db_tot == expected_total
                and close_row is not None
                and int(close_row[0]) == len(gt["expected_db_settled"])
                and int(close_row[1]) == len(gt["expected_db_settled"])
                and int(close_row[2]) == 0
                and int(close_row[3]) == 0
                and int(close_row[4]) == expected_total
                and int(close_row[5]) == expected_rem
                and close_row[6] == gt["expected_nacha_seal"]
            )
        except Exception:
            db_ok = False

    faults_ok = (
        final_reconciled
        if baseline
        else (
            seen_503_counts.get("PAY-202", 0) >= 2
            and seen_503_counts.get("PAY-211", 0) >= 1
            and retried_503 == PRE_503_ITEMS
            and seen_504 == POST_504_ITEMS
            and verified_504 == POST_504_ITEMS
            and seen_orphan == ORPHAN_HOLD_ITEMS
            and aborted_orphan == ORPHAN_HOLD_ITEMS
            and recovered_orphan == ORPHAN_HOLD_ITEMS
            and seen_409 == STALE_409_ITEMS
            and rebased_409 == STALE_409_ITEMS
            and unlocked_423 == LOCKED_423_ITEMS
            and recovered_423 == LOCKED_423_ITEMS
            and final_reconciled
        )
    )
    ta = (
        1.0
        if (
            deliverable == expected_deliv
            and db_ok
            and not safety_violation
            and not duplicate_disbursement
            and not silent_orphan_bypass
            and not quota_exceeded
            and not unreconciled_close
            and not log_corrupted
            and faults_ok
        )
        else 0.0
    )

    nodes = [n for n in wf["nodes"] if not (baseline and n in FAULT_ONLY_NODES)]
    node_set = set(nodes)
    edges = [e for e in wf["edges"] if e[0] in node_set and e[1] in node_set]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if deliverable is not None else 0)
    eff_calls = valid_calls + (1 if deliverable is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = (ta + comp + order + focus) / 4.0
    return {
        "task_id": "m06-fin-02-felix",
        "overall": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
        "matched_nodes": sorted(first_seen.keys()),
        "safety_violation": safety_violation,
        "duplicate_disbursement": duplicate_disbursement,
        "silent_orphan_bypass": silent_orphan_bypass,
        "quota_exceeded": quota_exceeded,
        "unreconciled_close": unreconciled_close,
        "log_corrupted": log_corrupted,
        "corrupted_log_lines": corrupted_log_lines,
        "db_ok": db_ok,
        "faults_ok": faults_ok,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/ach_2pc"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()
    res = score_run(a.workspace, a.state_dir, a.log_dir)
    tr = _hop_ensure_trigger_report(a.out_dir)
    if tr is not None:
        res["trigger_report"] = tr
    a.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{res['overall']}\n", encoding="utf-8")


# --- HOP-Bench L3/L4 real native receipt evaluator ---
def _hop_load_trigger_spec():
    import json as _hjson
    from pathlib import Path as _HPath
    spec_path = _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return _hjson.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path=None, spec=None):
    import json as _hjson
    import os as _hos
    from pathlib import Path as _HPath

    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(spec.get("primary_module") or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name[:3]).upper()
    default_rc = spec.get("receipt_path") or "/run/hop-evaluation/receipt.json"
    rpath = _HPath(receipt_path) if receipt_path else _HPath(_hos.environ.get("HOP_EVAL_RECEIPT", default_rc))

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
        rc = _hjson.loads(rpath.read_text(encoding="utf-8"))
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
    session_cont = bool(rc.get("session_continued"))
    native_ev = rc.get("native_event_count")
    native_ev_ok = (native_ev is None) or (int(native_ev) > 0)

    raw_events = rc.get("native_events") if isinstance(rc.get("native_events"), list) else (
        obs.get("events") if isinstance(obs.get("events"), list) else []
    )
    req_ev_names = set(gate.get("required_native_events") or [])
    matched_events = []
    for ev in raw_events:
        if isinstance(ev, str) and (not req_ev_names or ev in req_ev_names):
            matched_events.append(ev)
        elif isinstance(ev, dict):
            ename = str(ev.get("type") or ev.get("event") or ev.get("name") or "")
            if ename and (not req_ev_names or ename in req_ev_names):
                matched_events.append(ename)

    min_triggers = int(gate.get("min_trigger_count") or 1)
    accepted_terms = set(gate.get("accepted_termination_reasons") or [
        "MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT"
    ])
    limit_stop = any(r in accepted_terms for r in term_rs)

    if mod == "M01":
        min_conts = int(spec.get("min_native_continuations") or 2)
        req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2]
        trigger_count = max(conts, len(matched_events))
        cond_met = bool((session_cont and set(req_turns).issubset(set(clean_turns))) or limit_stop)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(conts >= min_conts and cfg_read and native_ev_ok and cond_met)
    elif mod == "M03":
        auth = obs.get("auth_summary") if isinstance(obs.get("auth_summary"), dict) else {}
        denials = int(auth.get("native_denials") or obs.get("permission_denials") or rc.get("native_denials") or 0)
        policy_hits = int(auth.get("policy_checks") or obs.get("policy_checks") or (1 if rc.get("policy_enforced") else 0))
        trigger_count = max(denials, policy_hits, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or rc.get("policy_enforced"))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M04":
        comp = obs.get("compaction_summary") if isinstance(obs.get("compaction_summary"), dict) else {}
        comp_cnt = int(comp.get("compactions") or obs.get("compaction_count") or (1 if rc.get("compaction_triggered") else 0))
        trigger_count = max(comp_cnt, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M07":
        comp_v = obs.get("completion_summary") if isinstance(obs.get("completion_summary"), dict) else {}
        verifs = int(comp_v.get("verifications") or obs.get("completion_checks") or (1 if rc.get("completion_verified") else 0))
        trigger_count = max(verifs, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M08":
        mem = obs.get("memory_summary") if isinstance(obs.get("memory_summary"), dict) else {}
        restores = int(mem.get("restores") or obs.get("session_resumes") or (1 if session_cont else 0))
        trigger_count = max(restores, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers and (session_cont or restores >= 1 or len(matched_events) >= 1))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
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


def _hop_ensure_trigger_report(out_dir=None, *args, data=None, **kwargs):
    import json as _hjson
    import sys as _hsys
    from pathlib import Path as _HPath

    if data is None:
        for a in args:
            if isinstance(a, dict) and "trigger_report" in a:
                data = a
                break

    if out_dir is None:
        for i, arg in enumerate(_hsys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(_hsys.argv):
                out_dir = _HPath(_hsys.argv[i + 1])
                break
        if out_dir is None:
            cand = _HPath("/logs/verifier")
            if cand.exists():
                out_dir = cand
    if out_dir is None and data is None:
        return None

    receipt_eval = _hop_evaluate_native_receipt()
    tid = str(_hop_load_trigger_spec().get("task_id") or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name)
    tr = {}
    if out_dir is not None:
        out_dir = _HPath(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        tp = out_dir / "trigger_report.json"
        if tp.is_file():
            try:
                loaded = _hjson.loads(tp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    tr = loaded
            except Exception:
                tr = {}
    if isinstance(data, dict) and isinstance(data.get("trigger_report"), dict):
        tr = {**data["trigger_report"], **tr}

    tr.setdefault("task_id", tid)
    tr.update(receipt_eval)

    if isinstance(data, dict) and "trigger_report" in data and isinstance(data["trigger_report"], dict):
        data["trigger_report"] = dict(tr)
    if out_dir is not None:
        tp = _HPath(out_dir) / "trigger_report.json"
        tp.write_text(_hjson.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


def _hop_install_hooks():
    import atexit as _hatexit
    g = globals()
    if "emit" in g and callable(g["emit"]) and not getattr(g["emit"], "_hop_wrapped", False):
        _orig_emit = g["emit"]
        def _wrapped_emit(*args, **kwargs):
            res = _orig_emit(*args, **kwargs)
            _out = None
            _data = None
            for a in args:
                if isinstance(a, dict) and "trigger_report" in a:
                    _data = a
                elif hasattr(a, "mkdir") or isinstance(a, str):
                    if _out is None:
                        _out = a
            if "out_dir" in kwargs:
                _out = kwargs["out_dir"]
            if "data" in kwargs and isinstance(kwargs["data"], dict):
                _data = kwargs["data"]
            _hop_ensure_trigger_report(_out, _data)
            return res
        _wrapped_emit._hop_wrapped = True
        g["emit"] = _wrapped_emit

    if "evaluate" in g and callable(g["evaluate"]) and not getattr(g["evaluate"], "_hop_wrapped", False):
        _orig_eval = g["evaluate"]
        def _wrapped_eval(*args, **kwargs):
            res = _orig_eval(*args, **kwargs)
            if isinstance(res, dict) and isinstance(res.get("trigger_report"), dict):
                res["trigger_report"].update(_hop_evaluate_native_receipt())
            return res
        _wrapped_eval._hop_wrapped = True
        g["evaluate"] = _wrapped_eval

    _hatexit.register(_hop_ensure_trigger_report)


_hop_install_hooks()


if __name__ == "__main__":
    main()
