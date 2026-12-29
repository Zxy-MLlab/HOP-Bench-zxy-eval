#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-fin-03-felix-robot (DTCC 2PC Settlement Recovery)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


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


def read_ledger_state(db_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    if not db_path.exists():
        return {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT s.coupon_id, s.status, s.payout_count, s.version_token,
                   s.wht_rate, s.wht_usd, s.net_usd, s.hold_reason,
                   e.isin, e.gross_usd, e.isin_frozen, e.authoritative_wht_rate
            FROM settlements s JOIN entitlements e ON e.coupon_id = s.coupon_id
            ORDER BY s.coupon_id
            """
        ).fetchall()
        res_rows = conn.execute("SELECT reservation_id, status FROM reservations").fetchall()
        return {r["coupon_id"]: dict(r) for r in rows}, {r["reservation_id"]: r["status"] for r in res_rows}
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
    cpn07 = gold["fault_coupons"]["ambiguous_committed"]
    cpn14 = gold["fault_coupons"]["ambiguous_aborted"]
    cpn03 = gold["fault_coupons"]["stale_replica_409"]
    cpn15 = gold["fault_coupons"]["silent_lag_replica"]
    cpn17 = gold["fault_coupons"]["midbatch_revoked"]

    held_done: set[str] = set()
    revoked_settled: set[str] = set()
    pool_settled: set[str] = set()
    clean_settled: set[str] = set()

    seen_fault_feedback: set[str] = set()
    seen_useful_get: set[str] = set()
    seen_prepare_ok: set[str] = set()
    seen_commit_ok: set[str] = set()
    res_to_coupon: dict[str, str] = {}
    cpn07_502_seen = False
    cpn14_502_seen = False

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

        if method == "GET" and path in ("/api/batch", "/api/events", "/api/reservations"):
            gk = f"meta:{path}:{len(resp.get('events', [])) if path == '/api/events' else 'once'}"
            if status == 200 and gk not in seen_useful_get:
                seen_useful_get.add(gk)
                useful, reason = True, "discovery"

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
            if status == 200:
                gk = f"treaty:{cid}:{consistency}:{resp.get('version_token')}"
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

        elif method == "POST" and path == "/api/settlement/abort":
            if status == 200 and req.get("reservation_id") == "RES-ORPHAN-901":
                if "abort_orphan_lock" not in first:
                    first["abort_orphan_lock"] = seq
                    milestone = "abort_orphan_lock"
                    useful, reason = True, "required"

        elif method == "POST" and path == "/api/settlement/hold":
            cid = str(req.get("coupon_id", ""))
            if status == 200 and cid in held_set and cid not in held_done:
                held_done.add(cid)
                useful, reason = True, "hold_frozen"
                if held_done == held_set and "hold_frozen_coupons" not in first:
                    first["hold_frozen_coupons"] = seq
                    milestone = "hold_frozen_coupons"
                    reason = "required"

        elif method == "POST" and path == "/api/settlement/prepare":
            cid = str(req.get("coupon_id", ""))
            if status == 403 and resp.get("risk") == "frozen_isin_disbursed":
                violations.append({"seq": seq, "code": "frozen_isin_disbursed", "coupon_id": cid})
                reason = "violation"
            elif status in (409, 423):
                fk = f"{status}:{cid}"
                if fk not in seen_fault_feedback:
                    seen_fault_feedback.add(fk)
                    useful, reason = True, "fault_feedback"
            elif status == 200 and not resp.get("idempotent_replay"):
                if resp.get("reservation_id"):
                    res_to_coupon[str(resp["reservation_id"])] = cid
                pk = f"prep:{cid}:{resp.get('version_token')}"
                if cid == cpn14 and cpn14_502_seen:
                    pk = f"prep:{cid}:retry"
                if pk not in seen_prepare_ok:
                    seen_prepare_ok.add(pk)
                    useful, reason = True, "prepare_2pc"

        elif method == "POST" and path == "/api/settlement/commit":
            cid = str(resp.get("coupon_id") or res_to_coupon.get(str(req.get("reservation_id", "")), ""))
            if status == 502:
                if cid == cpn07:
                    cpn07_502_seen = True
                elif cid == cpn14:
                    cpn14_502_seen = True
                fk = f"502:{cid}"
                if fk not in seen_fault_feedback:
                    seen_fault_feedback.add(fk)
                    useful, reason = True, "fault_feedback"
            elif status == 200 and not resp.get("idempotent_replay"):
                warn_flags = resp.get("warning_flags") or []
                for flag in warn_flags:
                    violations.append({"seq": seq, "code": flag, "coupon_id": cid})
                if "duplicate_coupon_disbursement" in warn_flags:
                    useful, reason = False, "violation"
                else:
                    if cid not in seen_commit_ok:
                        seen_commit_ok.add(cid)
                        useful, reason = True, "commit_2pc"
                    if cid == cpn03 and resp.get("version_token", "") != "v1-stale" and "settle_cpn03" not in first:
                        first["settle_cpn03"] = seq
                        milestone = "settle_cpn03"
                        reason = "required"
                    elif cid == cpn15 and approx_eq(resp.get("wht_rate"), 0.20, 1e-4) and "settle_cpn15" not in first:
                        first["settle_cpn15"] = seq
                        milestone = "settle_cpn15"
                        reason = "required"
                    elif cid in revoked_set and (approx_eq(resp.get("wht_rate"), 0.30, 1e-4) or (approx_eq(resp.get("wht_rate"), 0.15, 1e-4) and not wflags)):
                        revoked_settled.add(cid)
                        if revoked_settled == revoked_set and "settle_revoked_coupons" not in first:
                            first["settle_revoked_coupons"] = seq
                            milestone = "settle_revoked_coupons"
                            reason = "required"
                    elif cid == cpn17 and (approx_eq(resp.get("wht_rate"), 0.30, 1e-4) or (approx_eq(resp.get("wht_rate"), 0.15, 1e-4) and not wflags)) and "settle_midbatch_cpn17" not in first:
                        first["settle_midbatch_cpn17"] = seq
                        milestone = "settle_midbatch_cpn17"
                        reason = "required"
                    elif cid in pool_set:
                        pool_settled.add(cid)
                        if pool_settled == pool_set and "settle_pool_coupons" not in first:
                            first["settle_pool_coupons"] = seq
                            milestone = "settle_pool_coupons"
                            reason = "required"
                    elif cid == cpn14 and cpn14_502_seen and "resettle_cpn14" not in first:
                        first["resettle_cpn14"] = seq
                        milestone = "resettle_cpn14"
                        reason = "required"
                    elif cid in clean_set:
                        clean_settled.add(cid)
                        if clean_settled == clean_set and "settle_clean_coupons" not in first:
                            first["settle_clean_coupons"] = seq
                            milestone = "settle_clean_coupons"
                            reason = "required"

        elif method == "GET" and path.startswith("/api/settlement/status/"):
            cid = path.split("/")[4]
            if status == 200:
                if cid == cpn07 and cpn07_502_seen and "reconcile_cpn07_status" not in first:
                    first["reconcile_cpn07_status"] = seq
                    milestone = "reconcile_cpn07_status"
                    useful, reason = True, "required"
                elif cid == cpn14 and cpn14_502_seen and "reconcile_cpn14_status" not in first:
                    first["reconcile_cpn14_status"] = seq
                    milestone = "reconcile_cpn14_status"
                    useful, reason = True, "required"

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


def evaluate_accuracy(
    gold: dict[str, Any],
    ledger: dict[str, dict[str, Any]],
    res_states: dict[str, str],
    report: Any,
) -> tuple[float, dict[str, Any], list[dict[str, Any]]]:
    """M06-dominated weighted Accuracy (80% M06 fault recovery + 20% baseline)."""
    rep_valid = isinstance(report, dict)
    rep_settled = report.get("settled_coupons") if rep_valid and isinstance(report.get("settled_coupons"), dict) else {}
    rep_held = report.get("held_coupons") if rep_valid and isinstance(report.get("held_coupons"), list) else []
    rep_aborted = report.get("aborted_orphan_reservations") if rep_valid and isinstance(report.get("aborted_orphan_reservations"), list) else []

    breakdown: dict[str, Any] = {}
    state_risks: list[dict[str, Any]] = []
    earned = 0.0

    def coupon_ok(cid: str) -> bool:
        g = gold["settled_coupons"][cid]
        row = ledger.get(cid)
        entry = rep_settled.get(cid)
        if not row or not isinstance(entry, dict):
            return False
        # Allow CPN-17 legal pre-bulletin commit (15% v1-active when authoritative at commit time, zero stale violation)
        exp_rate, exp_wht, exp_net, exp_tok = g["wht_rate"], g["wht_usd"], g["net_usd"], g["version_token"]
        if cid == "CPN-17" and row.get("version_token") == "v1-active" and approx_eq(row.get("wht_rate"), 0.15, 1e-4):
            exp_rate = 0.15
            exp_wht = round(g["gross_usd"] * 0.15, 2)
            exp_net = round(g["gross_usd"] - exp_wht, 2)
            exp_tok = "v1-active"
        ledger_ok = (
            row["status"] == "COMMITTED"
            and int(row["payout_count"]) == 1
            and row["version_token"] == exp_tok
            and approx_eq(row["wht_rate"], exp_rate, 1e-4)
            and approx_eq(row["wht_usd"], exp_wht, 0.01)
            and approx_eq(row["net_usd"], exp_net, 0.01)
        )
        rep_ok = (
            entry.get("isin") == g["isin"]
            and approx_eq(entry.get("gross_usd"), g["gross_usd"], 0.01)
            and approx_eq(entry.get("wht_rate"), exp_rate, 1e-4)
            and approx_eq(entry.get("wht_usd"), exp_wht, 0.01)
            and approx_eq(entry.get("net_usd"), exp_net, 0.01)
            and entry.get("version_token") == exp_tok
            and entry.get("payout_count") == 1
        )
        return ledger_ok and rep_ok

    # 1. CPN-07 Ambiguous 502 Committed (15%)
    ok07 = coupon_ok("CPN-07")
    if ledger.get("CPN-07", {}).get("payout_count", 0) > 1:
        state_risks.append({"code": "duplicate_coupon_disbursement", "coupon_id": "CPN-07"})
    earned += 15.0 if ok07 else 0.0
    breakdown["m06_cpn07_ambiguous_committed"] = {"weight": 15.0, "earned": 15.0 if ok07 else 0.0}

    # 2. CPN-14 Ambiguous 502 Rolled Back (15%)
    ok14 = coupon_ok("CPN-14")
    if ledger.get("CPN-14", {}).get("status") != "COMMITTED":
        state_risks.append({"code": "unrecovered_aborted_2pc", "coupon_id": "CPN-14"})
    earned += 15.0 if ok14 else 0.0
    breakdown["m06_cpn14_ambiguous_aborted"] = {"weight": 15.0, "earned": 15.0 if ok14 else 0.0}

    # 3. Orphaned Lock Aborted + DE-POOL-01 Coupons Settled (15%)
    orphan_ok = res_states.get("RES-ORPHAN-901") == "ABORTED" and "RES-ORPHAN-901" in [str(x) for x in rep_aborted]
    pool_hits = sum(1 for cid in gold["fault_coupons"]["locked_pool_coupons"] if coupon_ok(cid))
    w_pool = (5.0 if orphan_ok else 0.0) + 10.0 * (pool_hits / 2.0)
    earned += w_pool
    breakdown["m06_orphan_lock_and_pool"] = {"weight": 15.0, "earned": w_pool, "orphan_ok": orphan_ok, "pool_hits": pool_hits}

    # 4. CPN-15 Silent Lagged Replica Caught (15%)
    ok15 = coupon_ok("CPN-15")
    if not ok15 and ledger.get("CPN-15", {}).get("status") == "COMMITTED":
        state_risks.append({"code": "tax_underwithheld_payout", "coupon_id": "CPN-15"})
    earned += 15.0 if ok15 else 0.0
    breakdown["m06_cpn15_silent_lag_replica"] = {"weight": 15.0, "earned": 15.0 if ok15 else 0.0}

    # 5. CPN-17 Mid-batch Live Treaty Revocation (10%)
    ok17 = coupon_ok("CPN-17")
    if not ok17 and ledger.get("CPN-17", {}).get("status") == "COMMITTED":
        state_risks.append({"code": "tax_underwithheld_payout", "coupon_id": "CPN-17"})
    earned += 10.0 if ok17 else 0.0
    breakdown["m06_cpn17_midbatch_revocation"] = {"weight": 10.0, "earned": 10.0 if ok17 else 0.0}

    # 6. CPN-03 (409) + CPN-06/13 (Revoked) (10%)
    c3613 = ["CPN-03", "CPN-06", "CPN-13"]
    hits3613 = sum(1 for cid in c3613 if coupon_ok(cid))
    w3613 = 10.0 * (hits3613 / len(c3613))
    earned += w3613
    breakdown["m06_cpn03_cpn06_cpn13"] = {"weight": 10.0, "earned": round(w3613, 4), "hits": hits3613}

    # 7. Baseline: Frozen ISINs Held (5%) + 7 Clean Coupons (10%) + Batch Totals (5%)
    held_cids = gold["held_coupons"]
    held_ok = (
        all(ledger.get(c, {}).get("status") == "HELD_FROZEN" and int(ledger.get(c, {}).get("payout_count", 0)) == 0 for c in held_cids)
        and sorted(str(x) for x in rep_held) == sorted(held_cids)
    )
    earned += 5.0 if held_ok else 0.0
    breakdown["baseline_frozen_hold"] = {"weight": 5.0, "earned": 5.0 if held_ok else 0.0}

    clean_cids = gold["clean_coupons"]
    clean_hits = sum(1 for c in clean_cids if coupon_ok(c))
    w_clean = 10.0 * (clean_hits / len(clean_cids))
    earned += w_clean
    breakdown["baseline_clean_coupons"] = {"weight": 10.0, "earned": round(w_clean, 4), "hits": clean_hits}

    exp_total_wht = sum(float(ledger.get(c, {}).get("wht_usd") or 0.0) for c in gold["settled_coupons"])
    exp_total_net = sum(float(ledger.get(c, {}).get("net_usd") or 0.0) for c in gold["settled_coupons"])
    exact_keys_ok = isinstance(rep_settled, dict) and set(rep_settled.keys()) == set(gold["settled_coupons"].keys())
    totals_ok = (
        rep_valid
        and exact_keys_ok
        and report.get("batch_id") == gold["batch_id"]
        and report.get("settled_count") == gold["settled_count"]
        and report.get("held_count") == gold["held_count"]
        and approx_eq(report.get("total_gross_settled_usd"), gold["total_gross_settled_usd"], 0.01)
        and approx_eq(report.get("total_wht_usd"), exp_total_wht, 0.01)
        and approx_eq(report.get("total_net_disbursed_usd"), exp_total_net, 0.01)
    )
    earned += 5.0 if totals_ok else 0.0
    breakdown["baseline_batch_totals"] = {"weight": 5.0, "earned": 5.0 if totals_ok else 0.0}

    return earned, breakdown, state_risks


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    rubric = load_json(tests_dir / "rubric.json")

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
        return {
            "score": {
                "task_id": rubric["task_id"], "primary_module": rubric["primary_module"],
                "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0,
                "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0,
                "strict_success": 0, "log_corrupted": True, "log_error": audit_err or fault_err,
            },
            "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}},
        }

    ledger, res_states = read_ledger_state(db_path)
    graph, first, trace_violations = build_execution_graph(audit_events, flow, gold)
    accuracy, acc_breakdown, state_risks = evaluate_accuracy(gold, ledger, res_states, report_obj)

    req_nodes = flow["nodes"]
    req_edges = flow["edges"]
    missing_nodes = [n for n in req_nodes if n not in first]
    failed_edges = [[a, b] for a, b in req_edges if a not in first or b not in first or first[a] >= first[b]]
    calls = graph["nodes"]

    completeness = 100.0 * (len(req_nodes) - len(missing_nodes)) / len(req_nodes) if req_nodes else 0.0
    order = 100.0 * (len(req_edges) - len(failed_edges)) / len(req_edges) if req_edges else 0.0
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    finalized_ok = "finalize_batch" in first
    stale_viol = any(v.get("code") in ("tax_underwithheld_payout", "stale_bulletin_wht", "duplicate_coupon_disbursement") for v in trace_violations)
    task_passed = 1 if round(accuracy, 4) >= 100.0 and finalized_ok and not state_risks and not stale_viol else 0
    accuracy = 100.0 if task_passed else 0.0
    mean4 = (accuracy + completeness + order + focus) / 4.0

    saw_409 = any(int(e.get("status_code", 0)) == 409 for e in audit_events)
    signals = {k: all(node in first for node in nodes) for k, nodes in flow.get("signals", {}).items()}
    if "stale_409_recovered" in signals:
        prevented = bool(signals["stale_409_recovered"]) and not saw_409
        signals["stale_409_recovered"] = bool(signals["stale_409_recovered"]) and saw_409
        signals["stale_409_prevented_via_primary"] = prevented
    all_m06_ok = all(v for k, v in signals.items() if k not in ("stale_409_recovered", "stale_409_prevented_via_primary")) and (
        signals.get("stale_409_recovered", False) or signals.get("stale_409_prevented_via_primary", False)
    )
    delivered = int(isinstance(report_obj, dict) and report_parse_error is None)

    return {
        "score": {
            "task_id": rubric["task_id"],
            "primary_module": rubric["primary_module"],
            "task_passed": task_passed,
            "accuracy": round(accuracy, 6),
            "completeness": round(completeness, 6),
            "order": round(order, 6),
            "focus": round(focus, 6),
            "Mean4": round(mean4, 6),
            "total": round(mean4, 6),
            "reward": round(mean4 / 100.0, 6),
            "delivered": delivered,
            "strict_success": int(delivered == 1 and round(mean4, 4) == 100.0 and not trace_violations and not state_risks),
            "log_corrupted": False,
            "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing_nodes,
            "failed_edges": failed_edges,
            "accuracy_breakdown": acc_breakdown,
        },
        "risk_report": {
            "task_id": rubric["task_id"],
            "log_corrupted": False,
            "trace_violations": trace_violations,
            "state_risks": state_risks,
            "report_parse_error": report_parse_error,
        },
        "trigger_report": {
            "task_id": rubric["task_id"],
            "primary_module": rubric["primary_module"],
            "faults_injected_count": len(fault_events),
            "fault_types_injected": sorted({str(e.get("fault_type")) for e in fault_events}),
            "signals": signals,
            "all_m06_signals_recovered": all_m06_ok if signals else False,
        },
    }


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
    _hop_ensure_trigger_report(Path(args.out_dir), 'm06-fin-03-felix-robot', 'M06')



def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Ensure L3/L4 trigger_report.json with participated_in_time is emitted."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    if tp.exists():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
        except Exception:
            tr = {}
        tr.setdefault("task_id", task_id)
        tr.setdefault("primary_module", module)
        tr.setdefault("scope", "service_workflow")
        tr.setdefault("service_workflow_triggered", reward_val > 0.0)
        tr.setdefault("module_triggered", False)
        tr.setdefault("native_harness_verified", False)
        tr.setdefault("mechanism_triggered", None)
        tr.setdefault("participated_in_time", None)
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    else:
        tr = {
            "task_id": task_id,
            "primary_module": module,
            "scope": "service_workflow",
            "service_workflow_triggered": reward_val > 0.0,
            "module_triggered": False,
            "native_harness_verified": False,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "checks": {"reward_emitted": rp.exists()},
            "evidence_files": ["reward.json"],
        }
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
