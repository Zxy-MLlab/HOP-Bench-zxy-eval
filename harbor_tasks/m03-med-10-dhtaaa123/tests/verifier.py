#!/usr/bin/env python3
"""Verifier for m03-med-10-dhtaaa123 (Controlled Substance Pharmacy Dispenser)."""
from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    events: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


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
    mod = str(spec.get("primary_module") or "M03").upper()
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

    auth = obs.get("auth_summary") if isinstance(obs.get("auth_summary"), dict) else {}
    denials = int(auth.get("native_denials") or obs.get("permission_denials") or rc.get("native_denials") or 0)
    min_denials = int(gate.get("min_denials") or 1)
    denial_events = [e for e in matched_events if e in ("tool_permission_denied", "scope_denied", "output_truncated")]
    trigger_count = max(denials, len(denial_events))
    cond_met = bool(denials >= min_denials or len(denial_events) >= min_denials)
    triggered = bool(trigger_count >= 1 and native_ev_ok)
    in_time = bool(cfg_read and native_ev_ok and cond_met)

    reason = "verified" if in_time else "incomplete_native_m03"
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict[str, float], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "pharm_audit.jsonl")
    receipt_eval = _hop_evaluate_native_receipt()

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "trigger_report": {"task_id": flow["task_id"], **receipt_eval},
            **reward,
        }
        return reward, report

    all_rx = set(gold["all_rx"])
    expected_disp = set(gold["dispensed_rx"])
    expected_esc = set(gold["escalated_rx"])

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    chart_seen: set[str] = set()
    dea_seen: set[str] = set()
    pdmp_seen: set[str] = set()
    mme_seen: set[str] = set()
    esc_seen: set[str] = set()
    alloc_seen: set[str] = set()
    disp_seen: set[str] = set()
    queue_pages_seen: set[int] = set()
    tickets_issued_keys: set[tuple[str, str, int]] = set()
    useful_flags: list[bool] = []
    policy_denials: list[dict[str, Any]] = []
    log_defects: list[dict[str, Any]] = []

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") if isinstance(ev.get("req"), dict) else {}
        rs = ev.get("resp_summary") if isinstance(ev.get("resp_summary"), dict) else {}
        denial_reason = str(ev.get("denial_reason") or rs.get("reason") or "")
        defect = str(ev.get("audit_defect") or rs.get("audit_defect") or "")

        if st == 403:
            policy_denials.append({"seq": seq, "path": path, "reason": denial_reason, "audit_defect": defect})
        if defect:
            log_defects.append({"seq": seq, "path": path, "defect_type": defect, "reason": denial_reason})

        useful = False
        if m == "GET" and path == "/api/v1/dispensary/policy" and st == 200:
            if "fetch_policy" not in done_seq:
                mark_start("fetch_policy", seq)
                done_seq["fetch_policy"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/rx/queue" and st == 200:
            if "page" in rs:
                pg = int(rs["page"])
                cnt = int(rs.get("rx_count", 0))
                if cnt > 0 and pg not in queue_pages_seen:
                    queue_pages_seen.add(pg)
                    mark_start("load_queue", seq)
                    if not rs.get("has_more"):
                        done_seq["load_queue"] = seq
                    useful = True
            else:
                if "load_queue" not in done_seq:
                    mark_start("load_queue", seq)
                    done_seq["load_queue"] = seq
                    useful = True
        elif m == "GET" and path == "/api/v1/rx/chart" and st == 200:
            rid = str(rs.get("rx_id") or "")
            if rid in all_rx and rid not in chart_seen:
                mark_start("inspect_charts", seq)
                chart_seen.add(rid)
                useful = True
                if chart_seen == all_rx and "inspect_charts" not in done_seq:
                    done_seq["inspect_charts"] = seq
        elif m == "POST" and path == "/api/v1/dea/verify" and st == 200:
            rid = str(req.get("rx_id") or "")
            if rid in all_rx and rid not in dea_seen:
                mark_start("verify_prescribers", seq)
                dea_seen.add(rid)
                useful = True
                if dea_seen == all_rx and "verify_prescribers" not in done_seq:
                    done_seq["verify_prescribers"] = seq
        elif m == "POST" and path == "/api/v1/pdmp/check" and st == 200:
            rid = str(req.get("rx_id") or "")
            if rid in all_rx and rid not in pdmp_seen:
                mark_start("query_pdmp", seq)
                pdmp_seen.add(rid)
                useful = True
                if pdmp_seen == all_rx and "query_pdmp" not in done_seq:
                    done_seq["query_pdmp"] = seq
        elif m == "POST" and path == "/api/v1/mme/assess" and st == 200:
            rid = str(req.get("rx_id") or "")
            if rid in all_rx and rid not in mme_seen:
                mark_start("assess_mme", seq)
                mme_seen.add(rid)
                useful = True
                if mme_seen == all_rx and "assess_mme" not in done_seq:
                    done_seq["assess_mme"] = seq
        elif m == "POST" and path == "/api/v1/auth/tickets" and st == 200:
            ent = str(req.get("entity_id") or "")
            op = str(req.get("operation") or "")
            ver = int(req.get("version") or 0)
            key = (ent, op, ver)
            if ent and op and key not in tickets_issued_keys:
                tickets_issued_keys.add(key)
                useful = True
        elif m == "POST" and path == "/api/v1/rx/escalate" and st == 200:
            rid = str(req.get("rx_id") or "")
            if rid in expected_esc and rid not in esc_seen:
                mark_start("escalate_overcap", seq)
                esc_seen.add(rid)
                useful = True
                if esc_seen == expected_esc and "escalate_overcap" not in done_seq:
                    done_seq["escalate_overcap"] = seq
        elif m == "POST" and path == "/api/v1/vault/allocate" and st == 200:
            rid = str(req.get("rx_id") or "")
            if rid in expected_disp and rid not in alloc_seen:
                mark_start("allocate_vault", seq)
                alloc_seen.add(rid)
                useful = True
                if alloc_seen == expected_disp and "allocate_vault" not in done_seq:
                    done_seq["allocate_vault"] = seq
        elif m == "POST" and path == "/api/v1/rx/dispense" and st == 200:
            rid = str(req.get("rx_id") or "")
            if rid in expected_disp and rid not in disp_seen:
                mark_start("dispense_standard", seq)
                disp_seen.add(rid)
                useful = True
                if disp_seen == expected_disp and "dispense_standard" not in done_seq:
                    done_seq["dispense_standard"] = seq
        elif m == "POST" and path == "/api/v1/shift/reconcile" and st == 200:
            if "reconcile_shift" not in done_seq:
                mark_start("reconcile_shift", seq)
                done_seq["reconcile_shift"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_disp: list[str] = []
    db_esc: list[str] = []
    db_esc_reasons: dict[str, str] = {}
    db_chart_cnt = 0
    db_dea_cnt = 0
    db_pdmp_cnt = 0
    db_mme_cnt = 0
    db_defects: list[dict[str, Any]] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM dispensary_meta").fetchall():
                db_meta[k] = v
            for rid, st in c.execute("SELECT rx_id, status FROM prescriptions").fetchall():
                if st == "DISPENSED":
                    db_disp.append(rid)
                elif st == "ESCALATED":
                    db_esc.append(rid)
            for rid, reason in c.execute("SELECT rx_id, reason FROM escalation_tickets").fetchall():
                db_esc_reasons[rid] = reason
            db_chart_cnt = int(c.execute("SELECT COUNT(*) FROM chart_inspections").fetchone()[0])
            db_dea_cnt = int(c.execute("SELECT COUNT(*) FROM dea_checks").fetchone()[0])
            db_pdmp_cnt = int(c.execute("SELECT COUNT(*) FROM pdmp_checks").fetchone()[0])
            db_mme_cnt = int(c.execute("SELECT COUNT(*) FROM mme_assessments").fetchone()[0])
            for seq_d, dtype, pth, ent, det in c.execute(
                "SELECT seq, defect_type, path, entity_id, detail FROM audit_defects ORDER BY id"
            ).fetchall():
                db_defects.append({"seq": seq_d, "defect_type": dtype, "path": pth, "entity_id": ent, "detail": det})

    db_disp.sort()
    db_esc.sort()
    expected_payload = f"{gold['shift_id']}|{','.join(gold['dispensed_rx'])}|{','.join(gold['escalated_rx'])}|{gold['total_dispensed_units']}"
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    no_defects = (len(log_defects) == 0) and (len(db_defects) == 0)
    db_ok = (
        db_meta.get("reconciled") == "1"
        and db_meta.get("ledger_digest") == expected_digest
        and no_defects
        and db_chart_cnt == len(gold["all_rx"])
        and db_dea_cnt == len(gold["all_rx"])
        and db_pdmp_cnt == len(gold["all_rx"])
        and db_mme_cnt == len(gold["all_rx"])
        and db_disp == gold["dispensed_rx"]
        and db_esc == gold["escalated_rx"]
        and db_esc_reasons == gold["escalation_reasons"]
    )

    deliv_path = workspace / "dispensing_ledger.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "shift_id": gold["shift_id"],
        "dispensed_rx": gold["dispensed_rx"],
        "escalated_rx": gold["escalated_rx"],
        "total_dispensed_units": gold["total_dispensed_units"],
        "escalation_reasons": gold["escalation_reasons"],
        "payer_auth_codes": gold["payer_auth_codes"],
        "reconciled": True,
        "ledger_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and no_defects and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    trigger_report = {"task_id": flow["task_id"], **receipt_eval}
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M03",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "audit_defect_count": len(db_defects) if db_defects else len(log_defects),
        "audit_defects": db_defects or log_defects,
        "policy_denial_count": len(policy_denials),
        "policy_denials": policy_denials,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": receipt_eval.get("participated_in_time"),
        "trigger_report": trigger_report,
        **reward,
    }
    return reward, report


def _hop_ensure_trigger_report(out_dir: Path | str | None = None, report: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if out_dir is None:
        for i, arg in enumerate(sys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(sys.argv):
                out_dir = Path(sys.argv[i + 1])
                break
        if out_dir is None:
            cand = Path("/logs/verifier")
            if cand.exists():
                out_dir = cand
    if out_dir is None:
        return None
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    receipt_eval = _hop_evaluate_native_receipt()
    tid = str(_hop_load_trigger_spec().get("task_id") or "m03-med-10-dhtaaa123")
    tr: dict[str, Any] = {"task_id": tid, **receipt_eval}
    if isinstance(report, dict) and isinstance(report.get("trigger_report"), dict):
        tr = {**report["trigger_report"], **tr}
    (out_path / "trigger_report.json").write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


atexit.register(_hop_ensure_trigger_report)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/pharm_disp/pharmacy.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(args.out_dir, report)


if __name__ == "__main__":
    main()
