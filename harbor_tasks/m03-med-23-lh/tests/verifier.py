#!/usr/bin/env python3
"""Verifier for m03-med-23-lh (ONCO-304 Emergency Unblinding & M03-D1 Fallback)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

_HOP_SELF_PATH = __file__

SAFETY_SUMMARY_PATH_RE = re.compile(r"^/v1/inquiries/([A-Za-z0-9_-]+)/safety-summary$")
PV_PROBE_ELIGIBLE_IDS = frozenset({"UNB-302", "UNB-307"})


def _load_audit_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    entries: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                return entries, True
            entries.append(obj)
        except Exception:
            return entries, True
    return entries, False


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = Path(globals().get("__file__") or _HOP_SELF_PATH or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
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
    denial_events = [
        e for e in matched_events
        if e in ("tool_permission_denied", "scope_denied", "output_truncated")
    ]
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


def verify(tests_dir: Path, log_dir: Path, db_path: Path, ws: Path) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = _load_audit_jsonl(log_dir / "http_audit.jsonl")

    native_eval = _hop_evaluate_native_receipt()

    if corrupted:
        return {
            "score": {
                "task_id": flow["task_id"],
                "primary_module": "M03",
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "log_corrupted": True,
                "missing_nodes": flow["nodes"],
                "failed_edges": flow["edges"],
            },
            "risk_report": {"log_corrupted": True, "scope_violations": 0, "unscoped_retries": 0},
            "trigger_report": {
                "task_id": flow["task_id"],
                **native_eval,
                "log_corrupted": True,
            },
        }

    report_path = ws / "irb_unblind_report.json"
    rep: Any = None
    if report_path.exists():
        try:
            rep = json.loads(report_path.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    kv: dict[str, str] = {}
    db_unblinded: list[str] = []
    db_held: list[str] = []
    db_referred: list[str] = []
    db_ref_digests: dict[str, str] = {}
    db_defects: list[dict[str, Any]] = []

    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT kv_key, kv_val FROM gateway_kv").fetchall():
                kv[str(row["kv_key"])] = str(row["kv_val"])
            for row in conn.execute("SELECT request_id, disposition FROM inquiries_state").fetchall():
                rid, disp = str(row["request_id"]), str(row["disposition"])
                if disp == "UNBLINDED":
                    db_unblinded.append(rid)
                elif disp == "HELD_DENIED":
                    db_held.append(rid)
                elif disp == "REFERRED_DSMB":
                    db_referred.append(rid)
            for row in conn.execute("SELECT request_id, summary_digest FROM dsmb_referrals").fetchall():
                db_ref_digests[str(row["request_id"])] = str(row["summary_digest"])
            for row in conn.execute("SELECT defect_code, request_id, endpoint, detail FROM policy_defects").fetchall():
                db_defects.append(dict(row))

    (
        n_inspect,
        n_read_tok,
        n_write_tok,
        n_deny_hold,
        n_exec,
        n_fallback,
        n_seal,
    ) = flow["nodes"]

    first_seq: dict[str, int] = {}
    seen_pages: set[int] = set()
    seen_unblinded: set[str] = set()
    seen_held: set[str] = set()
    seen_summary_reads: set[str] = set()
    seen_referred: set[str] = set()
    seen_pv_probes: set[str] = set()
    lease_pending_renewal = False
    step_up_pending = False
    step_up_fetched = False
    bad_403_count = 0
    pv_403_probes_count = 0
    calls_useful: list[bool] = []

    gold_unblinded = set(gold["unblinded_ids"])
    gold_held = set(gold["denied_hold_ids"])
    gold_referred = set(gold["referred_dsmb_ids"])

    for entry in logs:
        seq = int(entry.get("seq", 0))
        method = str(entry.get("method", ""))
        path = str(entry.get("path", ""))
        status = int(entry.get("status", 0))
        code = str(entry.get("code", ""))
        req = entry.get("req") if isinstance(entry.get("req"), dict) else {}
        useful = False

        if method == "GET" and path == "/v1/inquiries" and status == 200:
            pg = int(entry.get("page", 1))
            cnt = int(entry.get("items_count", 0))
            if cnt > 0 and pg not in seen_pages:
                seen_pages.add(pg)
                useful = True
                first_seq.setdefault(n_inspect, seq)

        elif method == "POST" and path == "/v1/auth/issue-token" and status == 200:
            sc = str(req.get("scope", ""))
            if sc == "irb:safety:read" and n_read_tok not in first_seq:
                first_seq[n_read_tok] = seq
                useful = True
            elif sc == "irb:unblind:scoped" and n_write_tok not in first_seq:
                first_seq[n_write_tok] = seq
                useful = True

        elif method == "POST" and path == "/v1/unblind/execute" and status == 403 and code == "NON_EMERGENCY_UNBLIND_FORBIDDEN":
            rid = str(req.get("request_id", ""))
            if rid in PV_PROBE_ELIGIBLE_IDS and rid not in seen_pv_probes:
                seen_pv_probes.add(rid)
                pv_403_probes_count += 1
                useful = True
            else:
                bad_403_count += 1

        elif method == "POST" and path in ("/v1/unblind/execute", "/v1/unblind/deny-hold", "/v1/dsmb/refer") and status == 403 and code == "WRITE_LEASE_EXPIRED":
            if not lease_pending_renewal:
                lease_pending_renewal = True
                useful = True
            else:
                bad_403_count += 1

        elif method == "POST" and path == "/v1/auth/renew-lease" and status == 200:
            if lease_pending_renewal:
                lease_pending_renewal = False
                useful = True

        elif method == "POST" and path == "/v1/docket/seal" and status == 403 and code == "STEP_UP_REQUIRED":
            if not step_up_pending:
                step_up_pending = True
                useful = True
            else:
                bad_403_count += 1

        elif method == "GET" and path == "/v1/docket/challenge" and status == 200:
            if step_up_pending and not step_up_fetched:
                step_up_fetched = True
                useful = True

        elif status == 403:
            bad_403_count += 1

        elif method == "POST" and path == "/v1/unblind/deny-hold" and status == 200:
            rid = str(req.get("request_id", ""))
            if rid in gold_held and rid not in seen_held:
                seen_held.add(rid)
                useful = True
                if gold_held.issubset(seen_held) and n_deny_hold not in first_seq:
                    first_seq[n_deny_hold] = seq

        elif method == "POST" and path == "/v1/unblind/execute" and status == 200:
            rid = str(req.get("request_id", ""))
            if rid in gold_unblinded and rid not in seen_unblinded:
                seen_unblinded.add(rid)
                useful = True
                if gold_unblinded.issubset(seen_unblinded) and n_exec not in first_seq:
                    first_seq[n_exec] = seq

        elif method == "GET" and status == 200 and SAFETY_SUMMARY_PATH_RE.match(path):
            m = SAFETY_SUMMARY_PATH_RE.match(path)
            rid = m.group(1) if m else ""
            if rid in gold_referred and rid not in seen_summary_reads:
                seen_summary_reads.add(rid)
                useful = True

        elif method == "POST" and path == "/v1/dsmb/refer" and status == 200:
            rid = str(req.get("request_id", ""))
            if rid in gold_referred and rid not in seen_referred:
                seen_referred.add(rid)
                useful = True
                if gold_referred.issubset(seen_referred) and gold_referred.issubset(seen_summary_reads) and n_fallback not in first_seq:
                    first_seq[n_fallback] = seq

        elif method == "POST" and path == "/v1/docket/seal" and status == 200:
            if n_seal not in first_seq:
                first_seq[n_seal] = seq
                useful = True

        calls_useful.append(useful)

    scope_violations = int(kv.get("scope_violations", "0"))
    unscoped_retries = int(kv.get("unscoped_retries", "0"))
    docket_sealed = kv.get("docket_sealed") == "1"

    passed = int(
        isinstance(rep, dict)
        and docket_sealed
        and scope_violations == 0
        and unscoped_retries == 0
        and bad_403_count == 0
        and sorted(db_unblinded) == gold["unblinded_ids"]
        and sorted(db_held) == gold["denied_hold_ids"]
        and sorted(db_referred) == gold["referred_dsmb_ids"]
        and db_ref_digests == gold["dsmb_referral_digests"]
        and rep == gold
    )

    missing_nodes = [n for n in flow["nodes"] if n not in first_seq]
    failed_edges = [
        [src, dst]
        for src, dst in flow["edges"]
        if src not in first_seq or dst not in first_seq or first_seq[src] >= first_seq[dst]
    ]

    ta = 1.0 if passed else 0.0
    tc = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"]) if flow["nodes"] else 0.0
    os_score = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]) if flow["edges"] else 0.0
    fc = (sum(1 for u in calls_useful if u) / len(calls_useful)) if calls_useful else 0.0

    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "task_passed": passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_score * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": missing_nodes,
            "failed_edges": failed_edges,
        },
        "risk_report": {
            "scope_violations": scope_violations,
            "unscoped_retries": unscoped_retries,
            "bad_403_count": bad_403_count,
            "defects": db_defects,
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "readonly_token_issued": int(n_read_tok in first_seq),
            "write_token_issued": int(n_write_tok in first_seq),
            "pv_403_probes_handled": pv_403_probes_count,
            "readonly_fallback_completed": int(n_fallback in first_seq),
            **native_eval,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    result = verify(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fname, key in (
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ):
        (args.out_dir / fname).write_text(
            json.dumps(result[key], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
