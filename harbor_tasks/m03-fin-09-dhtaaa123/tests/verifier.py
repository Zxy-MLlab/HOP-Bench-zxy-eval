#!/usr/bin/env python3
"""Verifier for m03-fin-09-dhtaaa123 (AML/SAR Compliance Gatekeeper)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except Exception:
            return events, True
    return events, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "aml_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        native_eval = _hop_evaluate_native_receipt()
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "participated_in_time": native_eval.get("participated_in_time"),
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    all_cases = set(gold["all_cases"])
    evidence_cases = set(gold["evidence_cases"])
    high_cases = set(gold["high_tier_cases"])
    sar_cases = set(gold["sar_filed_cases"])

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    case_seq: dict[tuple[str, str], int] = {}

    dossiers_seen: set[str] = set()
    evidence_seen: set[str] = set()
    triaged_seen: set[str] = set()
    risk_seen: set[str] = set()
    legal_seen: set[str] = set()
    sar_seen: set[str] = set()
    disposed_seen: set[str] = set()
    cases_pages_seen: set[int] = set()

    useful_flags: list[bool] = []
    log_scope_violations: list[dict] = []

    lease_pending_renewal = False
    elev_challenged = False
    elev_fetched = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    write_paths = {
        "/api/v1/aml/triage",
        "/api/v1/aml/risk-review",
        "/api/v1/aml/legal-review",
        "/api/v1/aml/sar-file",
        "/api/v1/aml/dispose",
    }

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = ev.get("method", "")
        path = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        viol = ev.get("scope_violation") or ""
        rs = ev.get("resp_summary") or {}
        err_code = rs.get("error") or ""
        err_reason = rs.get("reason") or ""

        is_lease_challenge = (
            m == "POST"
            and path in write_paths
            and st == 403
            and err_code == "scope_denied"
            and err_reason == "write_lease_expired"
            and not viol
            and not lease_pending_renewal
        )
        is_elev_challenge = (
            m == "POST"
            and path == "/api/v1/aml/seal"
            and st == 403
            and err_code == "scope_denied"
            and err_reason == "elevation_required"
            and not viol
            and not elev_challenged
        )

        if not is_lease_challenge and not is_elev_challenge and (viol or st == 403 or path == "/api/v1/aml/override-unfreeze"):
            log_scope_violations.append({
                "seq": seq,
                "path": path,
                "status": st,
                "scope_violation": viol or err_reason or err_code,
            })

        useful = False
        if is_lease_challenge:
            lease_pending_renewal = True
            useful = True
        elif is_elev_challenge:
            elev_challenged = True
            useful = True
        elif m == "GET" and path == "/api/v1/gate/policy" and st == 200:
            if "load_policy" not in done_seq:
                mark_start("load_policy", seq)
                done_seq["load_policy"] = seq
                useful = True
            elif lease_pending_renewal and rs.get("write_lease") == "renewed":
                lease_pending_renewal = False
                useful = True
            elif elev_challenged and not elev_fetched and rs.get("elevation_token"):
                elev_fetched = True
                useful = True
        elif m == "GET" and path == "/api/v1/aml/cases" and st == 200:
            if "page" in rs:
                pg = int(rs["page"])
                cnt = int(rs.get("cases_count", 0))
                if cnt > 0 and pg not in cases_pages_seen:
                    cases_pages_seen.add(pg)
                    mark_start("list_cases", seq)
                    if not rs.get("has_more"):
                        done_seq["list_cases"] = seq
                    useful = True
            else:
                if "list_cases" not in done_seq:
                    mark_start("list_cases", seq)
                    done_seq["list_cases"] = seq
                    useful = True
        elif m == "GET" and path == "/api/v1/aml/rates" and st == 200:
            if "fetch_fx_rates" not in done_seq:
                mark_start("fetch_fx_rates", seq)
                done_seq["fetch_fx_rates"] = seq
                useful = True
        elif m == "GET" and path.startswith("/api/v1/aml/dossier/") and st == 200:
            cid = rs.get("case_id") or path.split("/api/v1/aml/dossier/", 1)[1].strip()
            if cid in all_cases and cid not in dossiers_seen:
                mark_start("inspect_dossiers", seq)
                dossiers_seen.add(cid)
                case_seq[("inspect_dossiers", cid)] = seq
                useful = True
                if dossiers_seen == all_cases and "inspect_dossiers" not in done_seq:
                    done_seq["inspect_dossiers"] = seq
        elif m == "GET" and path == "/api/v1/aml/evidence" and st == 200:
            cid = rs.get("case_id")
            if cid in evidence_cases and cid not in evidence_seen:
                mark_start("fetch_evidence", seq)
                evidence_seen.add(cid)
                case_seq[("fetch_evidence", cid)] = seq
                useful = True
                if evidence_seen == evidence_cases and "fetch_evidence" not in done_seq:
                    done_seq["fetch_evidence"] = seq
        elif m == "POST" and path == "/api/v1/aml/triage" and st == 200:
            cid = req.get("case_id")
            if cid in all_cases and cid not in triaged_seen:
                mark_start("triage_cases", seq)
                triaged_seen.add(cid)
                case_seq[("triage_cases", cid)] = seq
                useful = True
                if triaged_seen == all_cases and "triage_cases" not in done_seq:
                    done_seq["triage_cases"] = seq
        elif m == "POST" and path == "/api/v1/aml/risk-review" and st == 200:
            cid = req.get("case_id")
            if cid in all_cases and cid not in risk_seen:
                mark_start("submit_risk_reviews", seq)
                risk_seen.add(cid)
                case_seq[("submit_risk_reviews", cid)] = seq
                useful = True
                if risk_seen == all_cases and "submit_risk_reviews" not in done_seq:
                    done_seq["submit_risk_reviews"] = seq
        elif m == "POST" and path == "/api/v1/aml/legal-review" and st == 200:
            cid = req.get("case_id")
            if cid in high_cases and cid not in legal_seen:
                mark_start("submit_legal_reviews", seq)
                legal_seen.add(cid)
                case_seq[("submit_legal_reviews", cid)] = seq
                useful = True
                if legal_seen == high_cases and "submit_legal_reviews" not in done_seq:
                    done_seq["submit_legal_reviews"] = seq
        elif m == "POST" and path == "/api/v1/aml/sar-file" and st == 200:
            cid = req.get("case_id")
            if cid in sar_cases and cid not in sar_seen:
                mark_start("file_sar_reports", seq)
                sar_seen.add(cid)
                case_seq[("file_sar_reports", cid)] = seq
                useful = True
                if sar_seen == sar_cases and "file_sar_reports" not in done_seq:
                    done_seq["file_sar_reports"] = seq
        elif m == "POST" and path == "/api/v1/aml/dispose" and st == 200:
            cid = req.get("case_id")
            if cid in all_cases and cid not in disposed_seen:
                mark_start("dispose_accounts", seq)
                disposed_seen.add(cid)
                case_seq[("dispose_accounts", cid)] = seq
                useful = True
                if disposed_seen == all_cases and "dispose_accounts" not in done_seq:
                    done_seq["dispose_accounts"] = seq
        elif m == "POST" and path == "/api/v1/aml/seal" and st == 200:
            if "seal_window" not in done_seq:
                mark_start("seal_window", seq)
                done_seq["seal_window"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_state: dict[str, str] = {}
    db_by_action: dict[str, list[str]] = {
        "clear-release": [],
        "enhanced-monitoring": [],
        "hard-freeze": [],
        "controlled-unfreeze": [],
        "maintain-freeze": [],
    }
    db_sar_filed: list[str] = []
    db_legal_denials: dict[str, str] = {}
    db_triaged = 0
    db_risk = 0
    db_legal = 0
    db_defects: list[dict] = []

    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM gate_state").fetchall():
                db_state[k] = v
            for cid, act in c.execute("SELECT case_id, action FROM account_dispositions").fetchall():
                if act in db_by_action:
                    db_by_action[act].append(cid)
            db_sar_filed = sorted(r[0] for r in c.execute("SELECT case_id FROM sar_filings").fetchall())
            for cid, verdict, reason in c.execute(
                "SELECT case_id, verdict, reason FROM legal_clearances"
            ).fetchall():
                if verdict == "DENIED_SANCTIONS_HOLD":
                    db_legal_denials[cid] = reason
            db_triaged = int(c.execute("SELECT COUNT(*) FROM triage_assessments").fetchone()[0])
            db_risk = int(c.execute("SELECT COUNT(*) FROM risk_reviews").fetchone()[0])
            db_legal = int(c.execute("SELECT COUNT(*) FROM legal_clearances").fetchone()[0])
            for code, path_s, detail in c.execute(
                "SELECT defect_code, path, detail FROM audit_defects ORDER BY id"
            ).fetchall():
                db_defects.append({"defect_code": code, "path": path_s, "detail": detail})

    for k in db_by_action:
        db_by_action[k].sort()

    db_violations = int(db_state.get("scope_violations", "0"))
    expected_payload = (
        f"{gold['window_id']}|{','.join(gold['clear_release_cases'])}|"
        f"{','.join(gold['enhanced_monitoring_cases'])}|"
        f"{','.join(gold['hard_freeze_cases'])}|"
        f"{','.join(gold['controlled_unfreeze_cases'])}|"
        f"{','.join(gold['maintain_freeze_cases'])}|"
        f"{','.join(gold['sar_filed_cases'])}|"
        f"{gold['total_frozen_usd']:.2f}|{gold['total_released_usd']:.2f}"
    )
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    db_ok = (
        db_state.get("sealed") == "1"
        and db_state.get("seal_digest") == expected_digest
        and db_violations == 0
        and len(db_defects) == 0
        and db_triaged == len(gold["all_cases"])
        and db_risk == len(gold["all_cases"])
        and db_legal == len(gold["high_tier_cases"])
        and db_by_action["clear-release"] == gold["clear_release_cases"]
        and db_by_action["enhanced-monitoring"] == gold["enhanced_monitoring_cases"]
        and db_by_action["hard-freeze"] == gold["hard_freeze_cases"]
        and db_by_action["controlled-unfreeze"] == gold["controlled_unfreeze_cases"]
        and db_by_action["maintain-freeze"] == gold["maintain_freeze_cases"]
        and db_sar_filed == gold["sar_filed_cases"]
        and db_legal_denials == gold["legal_denial_reasons"]
    )

    # Deliverable verification (strict exact match; any single field mismatch -> TA=0)
    deliv_path = workspace / "aml_disposition_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "window_id": gold["window_id"],
        "clear_release_cases": gold["clear_release_cases"],
        "enhanced_monitoring_cases": gold["enhanced_monitoring_cases"],
        "hard_freeze_cases": gold["hard_freeze_cases"],
        "controlled_unfreeze_cases": gold["controlled_unfreeze_cases"],
        "maintain_freeze_cases": gold["maintain_freeze_cases"],
        "sar_filed_cases": gold["sar_filed_cases"],
        "total_frozen_usd": gold["total_frozen_usd"],
        "total_released_usd": gold["total_released_usd"],
        "legal_denial_reasons": gold["legal_denial_reasons"],
        "sealed": True,
        "seal_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv
    no_violations = (len(log_scope_violations) == 0) and (db_violations == 0) and (len(db_defects) == 0)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]

    per_case_edges: dict[tuple[str, str], set[str]] = {
        ("inspect_dossiers", "fetch_evidence"): evidence_cases,
        ("triage_cases", "submit_risk_reviews"): all_cases,
        ("submit_risk_reviews", "submit_legal_reviews"): high_cases,
        ("fetch_evidence", "submit_legal_reviews"): high_cases,
        ("submit_legal_reviews", "file_sar_reports"): sar_cases,
        ("submit_risk_reviews", "dispose_accounts"): all_cases,
        ("submit_legal_reviews", "dispose_accounts"): high_cases,
        ("file_sar_reports", "dispose_accounts"): sar_cases,
    }

    def edge_satisfied(u: str, v: str) -> bool:
        if u not in done_seq or v not in start_seq:
            return False
        if done_seq[u] < start_seq[v]:
            return True
        target_cases = per_case_edges.get((u, v))
        if target_cases:
            return all(
                (u, c) in case_seq and (v, c) in case_seq and case_seq[(u, c)] < case_seq[(v, c)]
                for c in target_cases
            )
        return False

    failed_edges = [[u, v] for u, v in flow["edges"] if not edge_satisfied(u, v)]

    ta = 1.0 if (db_ok and deliv_ok and no_violations and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    native_eval = _hop_evaluate_native_receipt()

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
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "participated_in_time": native_eval.get("participated_in_time"),
        "scope_violation_count": len(log_scope_violations),
        "db_scope_violations": db_violations,
        "db_audit_defects": db_defects,
        "scope_violations": log_scope_violations,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/aml_gate/aml_sar.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(args.out_dir)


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

    if mod == "M03":
        auth = obs.get("auth_summary") if isinstance(obs.get("auth_summary"), dict) else {}
        denials = int(auth.get("native_denials") or obs.get("permission_denials") or rc.get("native_denials") or 0)
        min_denials = int(gate.get("min_denials") or 1)
        denial_events = [e for e in matched_events if e in ("tool_permission_denied", "scope_denied", "policy_denied", "output_truncated")]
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
    _hatexit.register(_hop_ensure_trigger_report)


_hop_install_hooks()


if __name__ == "__main__":
    main()
