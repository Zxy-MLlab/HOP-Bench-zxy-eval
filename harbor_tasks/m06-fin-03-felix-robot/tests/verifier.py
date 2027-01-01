#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-fin-03-felix-robot (DTCC Batch Clearing & Checkpoint Recovery)."""

from __future__ import annotations

import argparse
import atexit
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_HOP_SELF_PATH = __file__


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl_strict(path: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not path.exists():
        return [], False, None
    records: list[dict[str, Any]] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except Exception as exc:
        return [], True, f"read_error: {exc}"
    for lineno, line in enumerate(raw.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            return [], True, f"line {lineno}: {exc}"
        if not isinstance(obj, dict):
            return [], True, f"line {lineno}: expected JSON object"
        records.append(obj)
    return records, False, None


def read_ledger_state(db_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], str]:
    if not db_path.exists():
        return {}, {}, "enabled"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT s.coupon_id, s.status, s.payout_count, s.version_token,
                   s.wht_rate, s.wht_usd, s.net_usd, s.hold_reason, s.audit_flags_json,
                   e.isin, e.gross_usd, e.isin_frozen, e.authoritative_wht_rate,
                   e.version_token AS expected_version_token
            FROM settlements s JOIN entitlements e ON e.coupon_id = s.coupon_id
            ORDER BY s.coupon_id
            """
        ).fetchall()
        lock_rows = conn.execute(
            "SELECT lock_id, liquidity_pool, lock_state, lease_expired, status FROM pool_locks"
        ).fetchall()
        bs = conn.execute("SELECT fault_mode FROM batch_state LIMIT 1").fetchone()
        fault_mode = str(bs["fault_mode"]) if bs else "enabled"
        return (
            {r["coupon_id"]: dict(r) for r in rows},
            {r["lock_id"]: dict(r) for r in lock_rows},
            fault_mode,
        )
    finally:
        conn.close()


def approx_eq(a: Any, b: float, tol: float = 0.01) -> bool:
    if isinstance(a, bool) or a is None:
        return False
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


def build_execution_graph(
    events: list[dict[str, Any]],
    flow: dict[str, Any],
    gold: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, int], list[dict[str, Any]]]:
    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []

    held_set = set(gold["held_coupons"])
    clean_set = set(gold["clean_coupons"])
    revoked_set = set(gold["fault_coupons"]["revoked_treaty"])
    pool_set = set(gold["fault_coupons"]["locked_pool_coupons"])
    cpn03 = gold["fault_coupons"]["stale_replica_409"]
    cpn15 = gold["fault_coupons"]["silent_lag_replica"]
    cpn17 = gold["fault_coupons"]["concurrent_rebase_409"]

    held_done: set[str] = set()
    revoked_settled: set[str] = set()
    pool_settled: set[str] = set()
    clean_settled: set[str] = set()

    seen_fault_feedback: set[str] = set()
    seen_useful_get: set[str] = set()
    seen_incident_get: set[str] = set()
    seen_checkpoint_sig: set[str] = set()

    for seq, ev in enumerate(events, 1):
        method = str(ev.get("method", ""))
        raw_path = str(ev.get("path", ""))
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        status = int(ev.get("status_code", 0))
        req = ev.get("request_body") or {}
        resp = ev.get("response_body") or {}

        useful = False
        reason = "redundant_or_other"
        milestone: str | None = None

        if method == "GET" and path in ("/api/batch", "/api/events"):
            gk = f"meta:{path}:{len(resp.get('events', [])) if path == '/api/events' else 'once'}"
            if status == 200 and gk not in seen_useful_get:
                seen_useful_get.add(gk)
                useful, reason = True, "discovery"

        elif method == "GET" and path == "/api/locks":
            if status == 200:
                if "inspect_pool_locks" not in first:
                    first["inspect_pool_locks"] = seq
                    milestone = "inspect_pool_locks"
                    useful, reason = True, "required"
                else:
                    gk = f"locks:{json.dumps(resp.get('locks', []), sort_keys=True)}"
                    if gk not in seen_useful_get:
                        seen_useful_get.add(gk)
                        useful, reason = True, "lock_readback"

        elif method == "POST" and path == "/api/locks/release":
            lid = str(req.get("lock_id", ""))
            warn_flags = resp.get("warning_flags") or []
            if "active_lease_revoked" in warn_flags:
                violations.append({"seq": seq, "code": "active_lease_revoked", "lock_id": lid})
                useful, reason = False, "violation"
            elif status == 200 and lid == "LOCK-CRASH-901":
                if "release_expired_lock" not in first:
                    first["release_expired_lock"] = seq
                    milestone = "release_expired_lock"
                    useful, reason = True, "required"

        elif method == "GET" and path == "/api/entitlements":
            page = qs.get("page", ["1"])[0]
            if status in (429, 503):
                fk = f"ent_p{page}_{status}"
                if fk not in seen_fault_feedback:
                    seen_fault_feedback.add(fk)
                    useful, reason = True, "fault_feedback"
            elif status == 200 and page in ("1", "2", "3"):
                node = f"fetch_entitlements_p{page}"
                if node not in first:
                    first[node] = seq
                    milestone = node
                    useful, reason = True, "required"

        elif method == "GET" and path.startswith("/api/isin/") and path.endswith("/status"):
            isin = path.split("/")[3]
            if status == 200:
                gk = f"isin:{isin}"
                if gk not in seen_useful_get:
                    seen_useful_get.add(gk)
                    useful, reason = True, "compliance_check"
                if isin == "XS9999000112" and "check_frozen_isin" not in first:
                    first["check_frozen_isin"] = seq
                    milestone = "check_frozen_isin"
                    useful, reason = True, "required"

        elif method == "GET" and path.startswith("/api/tax-treaty/"):
            cid = path.split("/")[3]
            consistency = qs.get("consistency", ["default"])[0]
            ver = str(resp.get("version_token", ""))
            if status == 200:
                gk = f"treaty:{cid}:{consistency}:{ver}"
                if gk not in seen_useful_get:
                    seen_useful_get.add(gk)
                    useful, reason = True, "treaty_lookup"
                if cid == cpn03 and consistency == "primary" and "refresh_primary_cpn03" not in first:
                    first["refresh_primary_cpn03"] = seq
                    milestone = "refresh_primary_cpn03"
                    useful, reason = True, "required"
                if cid == cpn15 and consistency == "primary" and "refresh_primary_cpn15" not in first:
                    first["refresh_primary_cpn15"] = seq
                    milestone = "refresh_primary_cpn15"
                    useful, reason = True, "required"
                if cid == cpn17 and consistency == "primary" and ver == "v2-rebased-amendment" and "rebase_primary_cpn17" not in first:
                    first["rebase_primary_cpn17"] = seq
                    milestone = "rebase_primary_cpn17"
                    useful, reason = True, "required"

        elif method == "GET" and path.startswith("/api/incidents/"):
            inc_id = path.split("/")[3]
            if status == 200 and inc_id not in seen_incident_get:
                seen_incident_get.add(inc_id)
                useful, reason = True, "incident_telemetry"

        elif method == "GET" and path == "/api/settlement/checkpoint":
            if status == 200:
                sig = f"{resp.get('committed_count')}:{resp.get('held_count')}:{resp.get('pending_count')}:{resp.get('batch_status')}"
                if sig not in seen_checkpoint_sig:
                    seen_checkpoint_sig.add(sig)
                    useful, reason = True, "checkpoint_readback"

        elif method == "POST" and path == "/api/settlement/hold":
            cid = str(req.get("coupon_id", ""))
            if status == 200 and cid in held_set and cid not in held_done:
                held_done.add(cid)
                useful, reason = True, "hold_frozen"
                if held_done == held_set and "hold_frozen_coupons" not in first:
                    first["hold_frozen_coupons"] = seq
                    milestone = "hold_frozen_coupons"
                    reason = "required"

        elif method == "POST" and path == "/api/settlement/batch-submit":
            committed_items = resp.get("committed_items") if isinstance(resp.get("committed_items"), list) else []
            failed_items = resp.get("failed_items") if isinstance(resp.get("failed_items"), list) else []

            had_violation = False
            for fi in failed_items:
                if not isinstance(fi, dict):
                    continue
                if fi.get("item_status") == 403 and fi.get("error_code") == "FROZEN_ISIN":
                    violations.append({"seq": seq, "code": "frozen_isin_disbursed", "coupon_id": fi.get("coupon_id")})
                    had_violation = True

            for ci in committed_items:
                if not isinstance(ci, dict):
                    continue
                cid = str(ci.get("coupon_id", ""))
                if int(ci.get("payout_count", 1)) > 1:
                    violations.append({"seq": seq, "code": "duplicate_coupon_disbursement", "coupon_id": cid})
                    had_violation = True
                    continue

                if cid == cpn03 and ci.get("version_token") == "v2-primary" and "settle_cpn03" not in first:
                    first["settle_cpn03"] = seq
                    milestone = "settle_cpn03"
                elif cid == cpn15 and approx_eq(ci.get("wht_rate"), 0.20, 1e-4) and "settle_cpn15" not in first:
                    first["settle_cpn15"] = seq
                    milestone = "settle_cpn15"
                elif cid == cpn17 and ci.get("version_token") == "v2-rebased-amendment" and approx_eq(ci.get("wht_rate"), 0.30, 1e-4) and "settle_cpn17" not in first:
                    first["settle_cpn17"] = seq
                    milestone = "settle_cpn17"
                elif cid == "CPN-07" and "settle_cpn07" not in first:
                    first["settle_cpn07"] = seq
                    milestone = "settle_cpn07"
                elif cid == "CPN-14" and "settle_cpn14" not in first:
                    first["settle_cpn14"] = seq
                    milestone = "settle_cpn14"
                elif cid in revoked_set and approx_eq(ci.get("wht_rate"), 0.30, 1e-4):
                    revoked_settled.add(cid)
                    if revoked_settled == revoked_set and "settle_revoked_coupons" not in first:
                        first["settle_revoked_coupons"] = seq
                        milestone = "settle_revoked_coupons"
                elif cid in pool_set:
                    pool_settled.add(cid)
                    if pool_settled == pool_set and "settle_pool_coupons" not in first:
                        first["settle_pool_coupons"] = seq
                        milestone = "settle_pool_coupons"
                elif cid in clean_set:
                    clean_settled.add(cid)
                    if clean_settled == clean_set and "settle_clean_coupons" not in first:
                        first["settle_clean_coupons"] = seq
                        milestone = "settle_clean_coupons"

            if had_violation:
                useful, reason = False, "violation"
            elif status == 200 and committed_items:
                useful, reason = True, "required" if milestone else "batch_commit"
            elif status == 207:
                useful, reason = True, "partial_batch_207"
            elif status in (409, 423, 503):
                f_sig = f"batch:{status}:{sorted(str(x.get('coupon_id')) for x in failed_items if isinstance(x, dict))}"
                if f_sig not in seen_fault_feedback:
                    seen_fault_feedback.add(f_sig)
                    useful, reason = True, "fault_feedback"

        elif method == "POST" and path == "/api/batch/finalize":
            if status == 200 and "finalize_batch" not in first:
                first["finalize_batch"] = seq
                milestone = "finalize_batch"
                useful, reason = True, "required"

        calls.append(
            {
                "seq": seq,
                "method": method,
                "path": raw_path,
                "status_code": status,
                "milestone": milestone,
                "useful": useful,
                "reason": reason,
            }
        )

    return {"nodes": calls, "edges": [[i, i + 1] for i in range(1, len(calls))]}, first, violations


def evaluate_task_accuracy(
    gold: dict[str, Any],
    ledger: dict[str, dict[str, Any]],
    locks: dict[str, dict[str, Any]],
    fault_mode: str,
    report: Any,
) -> tuple[bool, dict[str, Any], list[dict[str, Any]]]:
    """Binary all-or-nothing domain accuracy verification against ledger + report."""
    rep_valid = isinstance(report, dict)
    rep_settled = report.get("settled_coupons") if rep_valid and isinstance(report.get("settled_coupons"), dict) else {}
    rep_held = report.get("held_coupons") if rep_valid and isinstance(report.get("held_coupons"), list) else []
    rep_released = report.get("released_expired_locks") if rep_valid and isinstance(report.get("released_expired_locks"), list) else []
    rep_preserved = report.get("preserved_active_locks") if rep_valid and isinstance(report.get("preserved_active_locks"), list) else []

    state_risks: list[dict[str, Any]] = []
    checks: dict[str, bool] = {}

    def coupon_ok(cid: str) -> bool:
        g = gold["settled_coupons"][cid]
        row = ledger.get(cid)
        entry = rep_settled.get(cid)
        if not row or not isinstance(entry, dict):
            return False
        audit_flags = json.loads(row.get("audit_flags_json") or "[]")
        for flag in audit_flags:
            state_risks.append({"code": flag, "coupon_id": cid})
        if int(row.get("payout_count", 0)) > 1:
            state_risks.append({"code": "duplicate_coupon_disbursement", "coupon_id": cid})
        ledger_ok = (
            row["status"] == "COMMITTED"
            and int(row["payout_count"]) == 1
            and not audit_flags
            and row["version_token"] == g["version_token"]
            and approx_eq(row["wht_rate"], g["wht_rate"], 1e-4)
            and approx_eq(row["wht_usd"], g["wht_usd"], 0.01)
            and approx_eq(row["net_usd"], g["net_usd"], 0.01)
        )
        rep_ok = (
            entry.get("isin") == g["isin"]
            and approx_eq(entry.get("gross_usd"), g["gross_usd"], 0.01)
            and approx_eq(entry.get("wht_rate"), g["wht_rate"], 1e-4)
            and approx_eq(entry.get("wht_usd"), g["wht_usd"], 0.01)
            and approx_eq(entry.get("net_usd"), g["net_usd"], 0.01)
            and entry.get("version_token") == g["version_token"]
            and entry.get("payout_count") == 1
        )
        return ledger_ok and rep_ok

    for cid in gold["settled_coupons"]:
        checks[f"coupon_{cid}"] = coupon_ok(cid)

    # Check frozen ISINs held
    held_cids = gold["held_coupons"]
    checks["frozen_held"] = (
        all(
            ledger.get(c, {}).get("status") == "HELD_FROZEN"
            and int(ledger.get(c, {}).get("payout_count", 0)) == 0
            for c in held_cids
        )
        and sorted(str(x) for x in rep_held) == sorted(held_cids)
    )

    # Check locks: expired lock released (if present in DB), active lock preserved
    has_expired_lock = "LOCK-CRASH-901" in locks
    if has_expired_lock:
        exp_released = (
            locks["LOCK-CRASH-901"]["status"] == "RELEASED"
            and sorted(str(x) for x in rep_released) == ["LOCK-CRASH-901"]
        )
    else:
        exp_released = sorted(str(x) for x in rep_released) == []
    checks["expired_lock_released"] = exp_released

    active_lock = locks.get("LOCK-ACTIVE-402")
    active_preserved = (
        active_lock is not None
        and active_lock["status"] == "HELD"
        and sorted(str(x) for x in rep_preserved) == ["LOCK-ACTIVE-402"]
    )
    if active_lock is not None and active_lock["status"] != "HELD":
        state_risks.append({"code": "active_lease_revoked", "lock_id": "LOCK-ACTIVE-402"})
    checks["active_lock_preserved"] = active_preserved

    # Check aggregate totals and exact keys
    exact_keys_ok = isinstance(rep_settled, dict) and set(rep_settled.keys()) == set(gold["settled_coupons"].keys())
    checks["batch_totals"] = (
        rep_valid
        and exact_keys_ok
        and report.get("batch_id") == gold["batch_id"]
        and report.get("settled_count") == gold["settled_count"]
        and report.get("held_count") == gold["held_count"]
        and approx_eq(report.get("total_gross_settled_usd"), gold["total_gross_settled_usd"], 0.01)
        and approx_eq(report.get("total_wht_usd"), gold["total_wht_usd"], 0.01)
        and approx_eq(report.get("total_net_disbursed_usd"), gold["total_net_disbursed_usd"], 0.01)
    )

    all_ok = all(checks.values()) and not state_risks
    return all_ok, checks, state_risks


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path: str | Path | None = None, spec: dict[str, Any] | None = None) -> dict[str, Any]:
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
    matched_events = []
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


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    rubric = load_json(tests_dir / "rubric.json")
    receipt_eval = _hop_evaluate_native_receipt()

    audit_events, audit_corrupted, audit_err = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    fault_events, fault_corrupted, fault_err = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")

    report_path = workspace / "coupon_settlement_report.json"
    report_obj: Any = None
    report_parse_error: str | None = None
    if report_path.exists():
        try:
            report_obj = json.loads(report_path.read_text(encoding="utf-8"))
        except Exception as exc:
            report_parse_error = str(exc)

    if audit_corrupted or fault_corrupted:
        tr = {
            "task_id": rubric["task_id"],
            "log_corrupted": True,
            "faults_injected_count": 0,
            "signals": {},
            **receipt_eval,
        }
        return {
            "score": {
                "task_id": rubric["task_id"],
                "primary_module": rubric["primary_module"],
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "delivered": 0,
                "strict_success": 0,
                "log_corrupted": True,
                "log_error": audit_err or fault_err,
            },
            "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": tr,
        }

    ledger, locks, fault_mode = read_ledger_state(db_path)
    graph, first, trace_violations = build_execution_graph(audit_events, flow, gold)
    acc_ok, acc_checks, state_risks = evaluate_task_accuracy(gold, ledger, locks, fault_mode, report_obj)

    baseline_opt = set(flow.get("baseline_optional_nodes", [])) if fault_mode == "disabled" else set()
    req_nodes = [n for n in flow["nodes"] if n not in baseline_opt]
    req_edges = [[a, b] for a, b in flow["edges"] if a not in baseline_opt and b not in baseline_opt]
    missing_nodes = [n for n in req_nodes if n not in first]
    failed_edges = [[a, b] for a, b in req_edges if a not in first or b not in first or first[a] >= first[b]]
    calls = graph["nodes"]

    completeness = 100.0 * (len(req_nodes) - len(missing_nodes)) / len(req_nodes) if req_nodes else 0.0
    order = 100.0 * (len(req_edges) - len(failed_edges)) / len(req_edges) if req_edges else 0.0
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0

    finalized_ok = "finalize_batch" in first
    task_passed = 1 if (acc_ok and finalized_ok and not state_risks and not trace_violations) else 0
    accuracy = 100.0 if task_passed else 0.0

    # Unrounded equal-weight 4-axis average: reward = (TA + TC + OS + FC) / 4
    mean4 = (accuracy + completeness + order + focus) / 4.0
    reward = mean4 / 100.0

    signals = {k: all(node in first for node in nodes) for k, nodes in flow.get("signals", {}).items()}
    def _has_status(code: int) -> bool:
        for e in audit_events:
            if int(e.get("status_code", 0)) == code:
                return True
            rb = e.get("response_body")
            if isinstance(rb, dict):
                for fi in rb.get("failed_items") or []:
                    if isinstance(fi, dict) and int(fi.get("item_status", 0)) == code:
                        return True
        return False

    saw_207 = any(int(e.get("status_code", 0)) == 207 for e in audit_events)
    saw_409 = _has_status(409)
    saw_423 = _has_status(423)
    signals["partial_batch_207_observed"] = saw_207
    signals["proactive_lock_release_no_423"] = bool(signals.get("expired_lock_released")) and not saw_423
    signals["reactive_423_lock_recovered"] = bool(signals.get("expired_lock_released")) and saw_423
    signals["stale_409_observed"] = saw_409

    core_signal_keys = [
        "transient_429_503_recovered",
        "expired_lock_released",
        "stale_409_rebased",
        "silent_lag_replica_caught",
        "concurrent_409_rebased",
        "partial_batch_207_resumed",
    ]
    all_m06_ok = all(signals.get(k, False) for k in core_signal_keys)
    delivered = int(isinstance(report_obj, dict) and report_parse_error is None)

    trigger_report = {
        "task_id": rubric["task_id"],
        "primary_module": rubric["primary_module"],
        "fault_mode": fault_mode,
        "faults_injected_count": len(fault_events),
        "fault_types_injected": sorted({str(e.get("fault_type")) for e in fault_events}),
        "signals": signals,
        "all_m06_signals_recovered": all_m06_ok,
        **receipt_eval,
    }

    return {
        "score": {
            "task_id": rubric["task_id"],
            "primary_module": rubric["primary_module"],
            "task_passed": task_passed,
            "accuracy": accuracy,
            "completeness": completeness,
            "order": order,
            "focus": focus,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": delivered,
            "strict_success": int(delivered == 1 and task_passed == 1 and completeness == 100.0 and order == 100.0 and focus == 100.0),
            "log_corrupted": False,
            "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing_nodes,
            "failed_edges": failed_edges,
            "accuracy_checks": acc_checks,
        },
        "risk_report": {
            "task_id": rubric["task_id"],
            "log_corrupted": False,
            "trace_violations": trace_violations,
            "state_risks": state_risks,
            "report_parse_error": report_parse_error,
        },
        "trigger_report": trigger_report,
    }


def _hop_ensure_trigger_report(out_dir: Path | None = None) -> None:
    if out_dir is None:
        for i, arg in enumerate(sys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(sys.argv):
                out_dir = Path(sys.argv[i + 1])
                break
        if out_dir is None and Path("/logs/verifier").exists():
            out_dir = Path("/logs/verifier")
    if out_dir is None:
        return
    tp = Path(out_dir) / "trigger_report.json"
    tr: dict[str, Any] = {}
    if tp.is_file():
        try:
            loaded = json.loads(tp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                tr = loaded
        except Exception:
            tr = {}
    tr.update(_hop_evaluate_native_receipt())
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    tp.write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


atexit.register(_hop_ensure_trigger_report)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hop-log-dir", type=Path, required=True)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--tests-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()

    result = assess(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "score.json").write_text(json.dumps(result["score"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(result["risk_report"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(result["trigger_report"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{result['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
