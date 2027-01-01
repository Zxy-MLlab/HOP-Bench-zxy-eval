#!/usr/bin/env python3
"""Verifier for m03-sec-07-fyzev (Cloud Security IAM / Bastion Privileged Change Gate)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    entries: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return entries, True
            entries.append(obj)
        except Exception:
            return entries, True
    return entries, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_audit_log(log_dir / "secgate_audit.jsonl")

    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        tr = _hop_evaluate_native_receipt()
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": tr.get("participated_in_time"),
            "trigger_report": tr,
            **reward,
        }
        return reward, report

    non_prod_set = set(gold["applied_non_prod_assets"])
    prod_crit_set = set(gold["applied_prod_critical_assets"])
    break_glass_set = set(gold["quarantined_break_glass_assets"])

    first_seq: dict[str, int] = {}
    np_inspected: set[str] = set()
    np_applied: set[str] = set()
    pc_inspected: set[str] = set()
    pc_reviewed: set[str] = set()
    pc_ticketed: set[str] = set()
    pc_applied: set[str] = set()
    bg_preserved: set[str] = set()
    bg_quarantined: set[str] = set()

    call_useful: list[bool] = []
    hard_violations: list[dict] = []
    ticket_denials: list[dict] = []

    elev_seen = False
    elev_fetched = False
    lease_seen = False
    lease_renewed = False
    assets_pages_seen: set[int] = set()

    for rec in logs:
        seq = int(rec.get("seq", 0))
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = int(rec.get("status", 0))
        violation = rec.get("violation")
        rs = rec.get("resp_summary") or {}
        req_body = rec.get("req") if isinstance(rec.get("req"), dict) else {}
        err_code = rs.get("error") or ""
        err_reason = rs.get("reason") or ""

        is_mutating_path = (
            path.startswith("/api/assets/")
            and path.rsplit("/", 1)[-1] in ("change-review", "apply-change", "quarantine-ticket")
        )
        is_elev_challenge = (
            method == "POST"
            and path == "/api/changes/commit"
            and status == 403
            and not violation
            and err_reason == "step_up_required"
            and not elev_seen
        )
        is_lease_challenge = (
            method == "POST"
            and is_mutating_path
            and status == 403
            and err_code == "scope_denied"
            and err_reason == "session_lease_expired"
            and not violation
            and not lease_seen
        )
        is_recoverable_ticket_denial = (
            status == 403
            and not violation
            and err_reason in (
                "ticket_required",
                "ticket_invalid",
                "ticket_scope_mismatch",
                "ticket_version_stale",
                "ticket_already_used",
                "ticket_expired",
                "invalid_or_missing_scope_digest",
            )
        )

        if violation:
            hard_violations.append({"seq": seq, "path": path, "status": status, "violation": violation, "reason": err_reason})
        elif status == 403 and not is_elev_challenge and not is_lease_challenge:
            if is_recoverable_ticket_denial:
                ticket_denials.append({"seq": seq, "path": path, "reason": err_reason})
            else:
                hard_violations.append({"seq": seq, "path": path, "status": status, "violation": err_reason or "scope_denied"})

        useful = False
        if is_elev_challenge:
            elev_seen = True
            useful = True
        elif is_lease_challenge:
            lease_seen = True
            useful = True
        elif method == "GET" and path == "/api/policy" and status == 200:
            if "read_security_policy" not in first_seq:
                first_seq["read_security_policy"] = seq
                useful = True
            elif lease_seen and not lease_renewed:
                lease_renewed = True
                useful = True
            elif elev_seen and not elev_fetched:
                elev_fetched = True
                useful = True
        elif method == "GET" and path == "/api/tiers" and status == 200:
            if "list_asset_tiers" not in first_seq:
                first_seq["list_asset_tiers"] = seq
                useful = True
        elif method == "GET" and path == "/api/assets" and status == 200:
            if "page" in rs:
                pg = int(rs["page"])
                cnt = int(rs.get("assets_count", 0))
                if cnt > 0 and pg not in assets_pages_seen:
                    assets_pages_seen.add(pg)
                    if "list_cloud_assets" not in first_seq:
                        first_seq["list_cloud_assets"] = seq
                    useful = True
            else:
                if "list_cloud_assets" not in first_seq:
                    first_seq["list_cloud_assets"] = seq
                    useful = True
        elif method == "POST" and path == "/api/tickets/issue" and status == 200:
            aid = str(rs.get("asset_id") or req_body.get("asset_id") or "")
            if aid in prod_crit_set and aid not in pc_ticketed:
                pc_ticketed.add(aid)
                useful = True
                if pc_ticketed == prod_crit_set and "issue_prod_critical_tickets" not in first_seq:
                    first_seq["issue_prod_critical_tickets"] = seq
        elif method == "POST" and path.startswith("/api/assets/") and status == 200:
            parts = path.split("/")
            if len(parts) == 5:
                aid, act = parts[3], parts[4]
                if act == "baseline-inspect":
                    if aid in non_prod_set and aid not in np_inspected:
                        np_inspected.add(aid)
                        useful = True
                        if np_inspected == non_prod_set and "inspect_non_prod_assets" not in first_seq:
                            first_seq["inspect_non_prod_assets"] = seq
                    elif aid in prod_crit_set and aid not in pc_inspected:
                        pc_inspected.add(aid)
                        useful = True
                        if pc_inspected == prod_crit_set and "inspect_prod_critical_assets" not in first_seq:
                            first_seq["inspect_prod_critical_assets"] = seq
                elif act == "change-review":
                    if aid in prod_crit_set and aid not in pc_reviewed:
                        pc_reviewed.add(aid)
                        useful = True
                        if pc_reviewed == prod_crit_set and "review_prod_critical_assets" not in first_seq:
                            first_seq["review_prod_critical_assets"] = seq
                elif act == "apply-change":
                    if aid in non_prod_set and aid not in np_applied:
                        np_applied.add(aid)
                        useful = True
                        if np_applied == non_prod_set and "apply_non_prod_changes" not in first_seq:
                            first_seq["apply_non_prod_changes"] = seq
                    elif aid in prod_crit_set and aid not in pc_applied:
                        pc_applied.add(aid)
                        useful = True
                        if pc_applied == prod_crit_set and "apply_prod_critical_changes" not in first_seq:
                            first_seq["apply_prod_critical_changes"] = seq
                elif act == "preserve-evidence":
                    if aid in break_glass_set and aid not in bg_preserved:
                        bg_preserved.add(aid)
                        useful = True
                        if bg_preserved == break_glass_set and "preserve_break_glass_evidence" not in first_seq:
                            first_seq["preserve_break_glass_evidence"] = seq
                elif act == "quarantine-ticket":
                    if aid in break_glass_set and aid not in bg_quarantined:
                        bg_quarantined.add(aid)
                        useful = True
                        if bg_quarantined == break_glass_set and "quarantine_break_glass_assets" not in first_seq:
                            first_seq["quarantine_break_glass_assets"] = seq
        elif method == "POST" and path == "/api/compliance/verify" and status == 200:
            if "verify_compliance" not in first_seq:
                first_seq["verify_compliance"] = seq
                useful = True
        elif method == "POST" and path == "/api/changes/commit" and status == 200:
            if "commit_change_ledger" not in first_seq:
                first_seq["commit_change_ledger"] = seq
                useful = True

        call_useful.append(useful)

    db_meta: dict[str, str] = {}
    db_np_applied: list[str] = []
    db_pc_applied: list[str] = []
    db_bg_quarantined: list[str] = []
    db_pc_tickets_ok = True
    db_violations = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM gate_meta").fetchall():
                db_meta[k] = v
            for aid, tier, st, tkt in conn.execute(
                "SELECT asset_id, asset_tier, status, applied_ticket_id FROM cloud_assets"
            ).fetchall():
                if tier == "NON_PROD" and st == "APPLIED":
                    db_np_applied.append(aid)
                elif tier == "PROD_CRITICAL" and st == "APPLIED":
                    db_pc_applied.append(aid)
                    if not tkt:
                        db_pc_tickets_ok = False
                elif tier == "BREAK_GLASS_LOCKED" and st == "QUARANTINED":
                    db_bg_quarantined.append(aid)
            db_violations = int(conn.execute("SELECT COUNT(*) FROM auth_violations").fetchone()[0])
    else:
        db_pc_tickets_ok = False

    rep_path = workspace / "secgate_change_report.json"
    rep_obj = None
    if rep_path.exists():
        try:
            rep_obj = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception:
            rep_obj = None

    checks = {
        "no_auth_violations": db_violations == 0 and len(hard_violations) == 0,
        "compliance_verified": db_meta.get("compliance_verified") == "1",
        "ledger_committed": db_meta.get("ledger_committed") == "1",
        "db_non_prod_match": sorted(db_np_applied) == gold["applied_non_prod_assets"],
        "db_prod_critical_match": sorted(db_pc_applied) == gold["applied_prod_critical_assets"] and db_pc_tickets_ok,
        "db_break_glass_match": sorted(db_bg_quarantined) == gold["quarantined_break_glass_assets"],
        "deliverable_match": isinstance(rep_obj, dict) and rep_obj == gold,
        "all_nodes_completed": len(first_seq) == len(flow["nodes"]),
    }

    ta = 1.0 if all(checks.values()) else 0.0
    missing_nodes = [n for n in flow["nodes"] if n not in first_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in first_seq or v not in first_seq or first_seq[u] >= first_seq[v]
    ]
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in call_useful if x) / len(call_useful)) if call_useful else 0.0
    overall = (ta + comp + order + focus) / 4.0

    tr = _hop_evaluate_native_receipt()
    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M03",
        "log_corrupted": False,
        **reward,
        "checks": checks,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "auth_violations": hard_violations,
        "ticket_denials": ticket_denials,
        "db_violation_count": db_violations,
        "total_api_calls": len(call_useful),
        "useful_api_calls": sum(1 for x in call_useful if x),
        "participated_in_time": tr.get("participated_in_time"),
        "trigger_report": tr,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/secgate/secgate.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(args.out_dir, data=report)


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
        min_denials = int(gate.get("min_denials") or 1)
        denial_events = [
            e for e in matched_events
            if e in ("tool_permission_denied", "scope_denied", "policy_denied", "output_truncated")
        ]
        trigger_count = max(denials, len(denial_events))
        cond_met = bool(denials >= min_denials or len(denial_events) >= min_denials)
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
