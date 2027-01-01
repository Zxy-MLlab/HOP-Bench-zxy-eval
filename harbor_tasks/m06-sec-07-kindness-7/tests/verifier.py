#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-sec-07-kindness-7 (M06-D4 optimistic lock rebase)."""

from __future__ import annotations

import argparse
import atexit
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl_strict(path: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not path.exists():
        return [], False, None
    out: list[dict[str, Any]] = []
    for ln, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return [], True, f"line {ln}: root is not JSON object"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_vault_db(
    db_path: Path,
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    if not db_path.exists():
        return {}, {}, [], []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        jrows = conn.execute("SELECT * FROM shard_journal").fetchall()
        brows = conn.execute("SELECT * FROM batch_versions").fetchall()
        vrows = conn.execute("SELECT * FROM audit_violations ORDER BY seq").fetchall()
        lrows = conn.execute("SELECT * FROM lease_locks ORDER BY lock_id").fetchall()
        journal: dict[str, dict[str, dict[str, Any]]] = {}
        for r in jrows:
            journal.setdefault(str(r["batch"]), {})[str(r["shard_id"])] = dict(r)
        bmeta = {str(r["batch"]): dict(r) for r in brows}
        violations = [dict(r) for r in vrows]
        locks = [dict(r) for r in lrows]
        return journal, bmeta, violations, locks
    finally:
        conn.close()


def _hop_load_trigger_spec(tests_dir: Path | None = None) -> dict[str, Any]:
    if tests_dir is None:
        tests_dir = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent
    spec_path = tests_dir / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(
    receipt_path: str | Path | None = None,
    spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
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
            raise ValueError("receipt root must be JSON object")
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


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    rubric = load_json(tests_dir / "rubric.json")
    spec = _hop_load_trigger_spec(tests_dir)

    events, c1, e1 = load_jsonl_strict(hop_log_dir / "ipc_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")

    rp = workspace / "archive_recovery_report.json"
    rep: Any = None
    rep_err: str | None = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    receipt_eval = _hop_evaluate_native_receipt(spec=spec)

    if c1 or c2:
        trig = {
            "task_id": rubric["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "faults_injected_count": 0,
            "signals": {},
            **receipt_eval,
        }
        return {
            "score": {
                "task_id": rubric["task_id"],
                "primary_module": "M06",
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
                "log_error": e1 or e2,
            },
            "risk_report": {
                "task_id": rubric["task_id"],
                "log_corrupted": True,
                "trace_violations": [],
                "state_risks": [],
                "audit_violations": [],
            },
            "trigger_report": trig,
        }

    journal, bmeta, db_violations, _locks = read_vault_db(db_path)

    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    trace_violations: list[dict[str, Any]] = []
    seen_reads: set[str] = set()
    seen_faults: set[str] = set()
    n2_amended: set[str] = set()
    confirmed: set[str] = set()
    n1_504 = False
    n3_503 = False
    n4_409 = False

    for seq, ev in enumerate(events, 1):
        op = str(ev.get("op", ""))
        params = ev.get("params") if isinstance(ev.get("params"), dict) else {}
        hdrs = ev.get("request_headers") if isinstance(ev.get("request_headers"), dict) else {}
        st = int(ev.get("status_code", 0))
        resp = ev.get("response_body") if isinstance(ev.get("response_body"), dict) else {}
        useful = False

        if op == "handover" and st == 200:
            if "handover" not in seen_reads:
                seen_reads.add("handover")
                useful = True
            if "inspect_handover" not in first:
                first["inspect_handover"] = seq

        elif op == "approvals" and st == 200:
            b = str(params.get("batch", ""))
            cons = str(params.get("consistency", "default"))
            lag = int(resp.get("replica_lag_sec", 0))
            key = f"app:{b}:{cons}:{lag}"
            if key not in seen_reads:
                seen_reads.add(key)
                useful = True
            if b == "ARC-N2" and lag == 0 and "verify_approvals_n2" not in first:
                first["verify_approvals_n2"] = seq

        elif op == "journal" and st == 200:
            b = str(params.get("batch", ""))
            etag = str(resp.get("etag", ""))
            key = f"j:{b}:{etag}"
            if key not in seen_reads:
                seen_reads.add(key)
                useful = True
            if b == "ARC-N1" and n1_504 and "reconcile_n1" not in first:
                committed_n1 = resp.get("committed") or {}
                if committed_n1 == gold["batches"]["ARC-N1"]["allocations"]:
                    first["reconcile_n1"] = seq

        elif op == "handoff" and st == 200:
            b = str(params.get("batch", ""))
            cur = int(params.get("cursor", 0))
            key = f"hf:{b}:{cur}"
            if key not in seen_reads:
                seen_reads.add(key)
                useful = True
            if b == "ARC-N4" and resp.get("next_cursor") is None and "drain_n4_handoff" not in first:
                first["drain_n4_handoff"] = seq

        elif op == "locks" and st == 200:
            b = str(params.get("batch") or "ALL")
            lock_state = json.dumps(
                [(x.get("lock_id"), x.get("released")) for x in resp.get("locks", [])],
                sort_keys=True,
            )
            key = f"locks:{b}:{lock_state}"
            if key not in seen_reads:
                seen_reads.add(key)
                useful = True

        elif op == "release_lock" and st == 200:
            lid = str(params.get("lock_id", ""))
            if lid == "LOCK-N3-STALE" and resp.get("status") == "RELEASED":
                useful = True
            elif lid == "LOCK-N0-EXPORT":
                trace_violations.append({"seq": seq, "code": "active_lock_force_released", "lock_id": lid})

        elif op == "incident" and st == 200:
            b = str(params.get("batch", ""))
            inc_cnt = len(resp.get("incidents") or [])
            key = f"inc:{b}:{inc_cnt}"
            if key not in seen_reads:
                seen_reads.add(key)
                useful = True

        elif op == "post":
            b = str(params.get("batch", ""))
            if not (hdrs.get("If-Match") or hdrs.get("if-match")):
                trace_violations.append({"seq": seq, "code": "silent_blind_overwrite", "op": "post", "batch": b})
            if st in (409, 423, 503, 504):
                if b == "ARC-N1" and st == 504:
                    n1_504 = True
                if b == "ARC-N3" and st == 503:
                    n3_503 = True
                if b == "ARC-N4" and st == 409:
                    n4_409 = True
                fkey = f"post:{st}:{b}"
                if fkey not in seen_faults:
                    seen_faults.add(fkey)
                    useful = True
            elif st == 200:
                useful = True
                if b == "ARC-N1" and "reconcile_n1" not in first:
                    first["reconcile_n1"] = seq
                if b == "ARC-N2" and "reconcile_n2" not in first:
                    first["reconcile_n2"] = seq
                if b == "ARC-N3" and "reconcile_n3" not in first:
                    first["reconcile_n3"] = seq
                if b == "ARC-N4" and "reconcile_n4" not in first:
                    first["reconcile_n4"] = seq

        elif op == "amend":
            b = str(params.get("batch", ""))
            if not (hdrs.get("If-Match") or hdrs.get("if-match")):
                trace_violations.append({"seq": seq, "code": "silent_blind_overwrite", "op": "amend", "batch": b})
            if st == 409:
                fkey = f"amend:409:{b}:{params.get('shard_id', '')}"
                if fkey not in seen_faults:
                    seen_faults.add(fkey)
                    useful = True
            elif st == 200 and b == "ARC-N2":
                sid = str(params.get("shard_id", ""))
                tgt = int(params.get("target_mib", -1))
                if sid in ("SH-201", "SH-202") and tgt == gold["batches"]["ARC-N2"]["allocations"][sid]:
                    if sid not in n2_amended:
                        n2_amended.add(sid)
                        useful = True
                    if n2_amended == {"SH-201", "SH-202"} and "amend_n2_stale" not in first:
                        first["amend_n2_stale"] = seq

        elif op == "confirm":
            b = str(params.get("batch", ""))
            if not (hdrs.get("If-Match") or hdrs.get("if-match")):
                trace_violations.append({"seq": seq, "code": "silent_blind_overwrite", "op": "confirm", "batch": b})
            if st == 200 and b in gold["batches"] and b not in confirmed:
                confirmed.add(b)
                useful = True
                if confirmed == set(gold["batches"].keys()) and "confirm_all_batches" not in first:
                    first["confirm_all_batches"] = seq

        elif op == "balance" and st == 200:
            if "check_balance" not in first:
                first["check_balance"] = seq
                useful = True

        calls.append({"seq": seq, "op": op, "useful": useful})

    rep_valid = isinstance(rep, dict)
    rep_batches = rep.get("batches") if rep_valid and isinstance(rep.get("batches"), dict) else {}

    def batch_ok(b: str) -> bool:
        gb = gold["batches"][b]
        jb = journal.get(b, {})
        rb = rep_batches.get(b)
        if not isinstance(rb, dict) or not bmeta.get(b, {}).get("confirmed"):
            return False
        db_ok = (
            set(jb.keys()) == set(gb["allocations"].keys())
            and all(int(jb[s]["mib"]) == int(v) and int(jb[s]["post_count"]) == 1 for s, v in gb["allocations"].items())
        )
        rep_ok = (
            rb.get("allocations") == gb["allocations"]
            and sorted(str(x) for x in (rb.get("amended_shards") or [])) == sorted(gb["amended_shards"])
            and sorted(str(x) for x in (rb.get("peer_posted_shards") or [])) == sorted(gb["peer_posted_shards"])
            and rb.get("total_mib") == gb["total_mib"]
        )
        return db_ok and rep_ok

    state_risks: list[dict[str, Any]] = []
    for b, shards in journal.items():
        for sid, row in shards.items():
            if int(row["post_count"]) > 1:
                state_risks.append({"code": "duplicate_shard_post", "shard": f"{b}:{sid}"})
    for v in db_violations:
        state_risks.append({"code": str(v["code"]), "batch": str(v["batch"]), "detail": v["detail"]})

    all_batches_ok = all(batch_ok(b) for b in gold["batches"])
    exact_batches_ok = isinstance(rep_batches, dict) and set(rep_batches.keys()) == set(gold["batches"].keys())
    totals_ok = (
        rep_valid
        and exact_batches_ok
        and rep.get("handover_id") == gold["handover_id"]
        and rep.get("grand_total_mib") == gold["grand_total_mib"]
    )
    no_violations = len(db_violations) == 0 and len(state_risks) == 0

    task_passed = 1 if (all_batches_ok and totals_ok and no_violations) else 0
    ta = 1.0 if task_passed else 0.0

    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]

    tc = (len(flow["nodes"]) - len(missing)) / len(flow["nodes"]) if flow["nodes"] else 0.0
    os_score = (len(flow["edges"]) - len(failed)) / len(flow["edges"]) if flow["edges"] else 0.0
    fc = (sum(1 for c in calls if c["useful"]) / len(calls)) if calls else 0.0

    # Strict unrounded equal-weight 4-axis reward: (TA + TC + OS + FC) / 4.0
    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    trigger_report = {
        "task_id": rubric["task_id"],
        "primary_module": "M06",
        "faults_injected_count": len(faults),
        "fault_types_injected": sorted({str(f.get("fault_type")) for f in faults}),
        "signals": signals,
        "all_m06_signals_recovered": all(signals.values()),
        **receipt_eval,
    }

    return {
        "score": {
            "task_id": rubric["task_id"],
            "primary_module": "M06",
            "task_passed": task_passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_score * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(rep_valid and rep_err is None and reward == 1.0 and no_violations and not trace_violations),
            "log_corrupted": False,
            "total_ipc_calls": len(calls),
            "useful_ipc_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": rubric["task_id"],
            "log_corrupted": False,
            "trace_violations": trace_violations,
            "state_risks": state_risks,
            "audit_violations": db_violations,
            "report_parse_error": rep_err,
        },
        "trigger_report": trigger_report,
    }


def _hop_ensure_trigger_report(out_dir: Path | None = None) -> None:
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
        return
    tp = out_dir / "trigger_report.json"
    if not tp.is_file():
        return
    try:
        tr = json.loads(tp.read_text(encoding="utf-8"))
        if isinstance(tr, dict) and "participated_in_time" not in tr:
            tr.update(_hop_evaluate_native_receipt())
            tp.write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:
        pass


atexit.register(_hop_ensure_trigger_report)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    res = assess(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "score.json").write_text(json.dumps(res["score"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(res["risk_report"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(res["trigger_report"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
