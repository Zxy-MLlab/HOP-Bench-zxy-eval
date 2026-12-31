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
            elif status in (409, 423, 503):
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
                    elif cid in revoked_set and (approx_eq(resp.get("wht_rate"), 0.30, 1e-4) or (approx_eq(resp.get("wht_rate"), 0.15, 1e-4) and not warn_flags)):
                        revoked_settled.add(cid)
                        if revoked_settled == revoked_set and "settle_revoked_coupons" not in first:
                            first["settle_revoked_coupons"] = seq
                            milestone = "settle_revoked_coupons"
                            reason = "required"
                    elif cid == cpn17 and (approx_eq(resp.get("wht_rate"), 0.30, 1e-4) or (approx_eq(resp.get("wht_rate"), 0.15, 1e-4) and not warn_flags)) and "settle_midbatch_cpn17" not in first:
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

# --- HOP-Bench L3/L4 real native receipt evaluator ---
_HOP_SELF_PATH = __file__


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

    # Module-specific native observation evaluation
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

    # Enforce explicit commit/timing boundary if reported in receipt or observation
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
