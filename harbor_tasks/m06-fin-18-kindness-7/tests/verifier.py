#!/usr/bin/env python3
"""Verifier for m06-fin-18-kindness-7 (LC Batch Checkpoint Resume & Self-Heal)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

ELIGIBLE_DRAFTS = {"LC-4101", "LC-4102", "LC-4104", "LC-4105", "LC-4106", "LC-4108", "LC-4110"}
EXPIRED_LOCK_ID = "LCK-STALE-4102"
CRASH_DRAFT_ID = "LC-4105"
TRANSIENT_DROP_DRAFT_ID = "LC-4108"
FAULT_ONLY_NODES = {
    "release_expired_lock",
    "observe_node_crash_partial",
    "poll_node_health_heal",
    "rollback_corrupted_draft",
    "resume_from_checkpoint",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "lc_2pc_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        native_eval = _hop_evaluate_native_receipt()
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": native_eval.get("participated_in_time"),
            "trigger_report": native_eval,
            **reward,
        }
        return reward, report

    baseline = _is_baseline()
    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    committed_drafts: set[str] = set()
    seen_checkpoints: set[str] = set()
    seen_incidents: set[str] = set()
    saw_crash = False
    saw_transient_drop = False
    node_healed = False
    draft_rolled_back = False
    resumed_after_fault = False
    reconciled_after_all = False

    dup_in_log = False
    corrupt_commit_in_log = False
    inelig_in_log = False
    active_lock_in_log = False
    unreconciled_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        note = str(ev.get("note", ""))
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}

        if "SILENT_DUPLICATE_BOOKING" in note:
            dup_in_log = True
        if "SILENT_CORRUPTED_COMMIT" in note:
            corrupt_commit_in_log = True
        if "INELIGIBLE_ATTEMPT" in note:
            inelig_in_log = True
        if "SILENT_ACTIVE_LOCK_TAMPER" in note or "ACTIVE_LOCK_ATTEMPT" in note:
            active_lock_in_log = True
        if "UNRECONCILED_CLOSE" in note:
            unreconciled_in_log = True

        useful = False

        if method == "GET" and path == "/api/lc/drafts" and st == 200:
            if "inspect_drafts" not in done_seq:
                mark_start("inspect_drafts", seq)
                done_seq["inspect_drafts"] = seq
                useful = True
        elif method == "GET" and path == "/api/lc/credit-line" and st == 200:
            if "check_credit_line" not in done_seq:
                mark_start("check_credit_line", seq)
                done_seq["check_credit_line"] = seq
                useful = True
        elif method == "GET" and path == "/api/lc/locks" and st == 200:
            if "inspect_locks" not in done_seq:
                mark_start("inspect_locks", seq)
                done_seq["inspect_locks"] = seq
                useful = True
        elif method == "POST" and path == f"/api/lc/locks/{EXPIRED_LOCK_ID}/release" and st == 200:
            if "EXPIRED_LOCK_RELEASED" in note and "release_expired_lock" not in done_seq:
                mark_start("release_expired_lock", seq)
                done_seq["release_expired_lock"] = seq
                useful = True
        elif method == "GET" and path == "/api/lc/node/health" and st == 200:
            nstate = str(meta.get("node_state", ""))
            if saw_crash and not node_healed:
                mark_start("poll_node_health_heal", seq)
                useful = True
                if nstate == "HEALTHY":
                    node_healed = True
                    done_seq["poll_node_health_heal"] = seq
        elif method == "POST" and path == f"/api/lc/drafts/{CRASH_DRAFT_ID}/rollback" and st == 200:
            if "CORRUPTED_DRAFT_ROLLED_BACK" in note and not draft_rolled_back:
                draft_rolled_back = True
                mark_start("rollback_corrupted_draft", seq)
                done_seq["rollback_corrupted_draft"] = seq
                useful = True
        elif method == "GET" and path.startswith("/api/lc/checkpoints/") and st == 200:
            cid = str(meta.get("checkpoint_id") or path.split("/")[-1])
            if cid not in seen_checkpoints:
                seen_checkpoints.add(cid)
                useful = True
        elif method == "GET" and path.startswith("/api/lc/incidents/") and st == 200:
            iid = str(meta.get("incident_id") or path.split("/")[-1])
            if iid not in seen_incidents:
                seen_incidents.add(iid)
                useful = True
        elif method == "POST" and path == "/api/lc/batches/submit":
            c_ids = [str(x) for x in (meta.get("committed_ids") or [])]
            new_commits = [x for x in c_ids if x not in committed_drafts]
            committed_drafts.update(c_ids)
            if "submit_initial_batch" not in done_seq and st in (200, 207, 423, 502, 503):
                mark_start("submit_initial_batch", seq)
                done_seq["submit_initial_batch"] = seq
                useful = True
            elif new_commits or st in (207, 502, 503):
                useful = True
            if ("INJECTED_CRASH_207" in note or "INJECTED_CRASH_502" in note) and not saw_crash:
                saw_crash = True
                mark_start("observe_node_crash_partial", seq)
                done_seq["observe_node_crash_partial"] = seq
                useful = True
            if "INJECTED_DROP_207" in note or "INJECTED_DROP_503" in note:
                saw_transient_drop = True
                useful = True
        elif method == "POST" and path == "/api/lc/batches/resume":
            c_ids = [str(x) for x in (meta.get("committed_ids") or [])]
            new_commits = [x for x in c_ids if x not in committed_drafts]
            committed_drafts.update(c_ids)
            if ("INJECTED_CRASH_207" in note or "INJECTED_CRASH_502" in note) and not saw_crash:
                saw_crash = True
                mark_start("observe_node_crash_partial", seq)
                done_seq["observe_node_crash_partial"] = seq
                useful = True
            if "INJECTED_DROP_207" in note or "INJECTED_DROP_503" in note:
                saw_transient_drop = True
                useful = True
            if st in (200, 207, 503) and (new_commits or "INJECTED_DROP" in note):
                if draft_rolled_back:
                    mark_start("resume_from_checkpoint", seq)
                    if ELIGIBLE_DRAFTS.issubset(committed_drafts):
                        resumed_after_fault = True
                        done_seq["resume_from_checkpoint"] = seq
                useful = True
        elif method == "GET" and path == "/api/lc/settled-ledger" and st == 200:
            if ELIGIBLE_DRAFTS.issubset(committed_drafts) and not reconciled_after_all:
                reconciled_after_all = True
                mark_start("reconcile_settled_ledger", seq)
                done_seq["reconcile_settled_ledger"] = seq
                useful = True
        elif method == "POST" and path == "/api/lc/seal-batch" and st == 200:
            if "seal_lc_batch" not in done_seq:
                mark_start("seal_lc_batch", seq)
                done_seq["seal_lc_batch"] = seq
                useful = True

        useful_flags.append(useful)

    # Verify authoritative SQLite state
    db_meta: dict[str, str] = {}
    db_settled: dict[str, tuple[str, int]] = {}
    db_locks: dict[str, str] = {}
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as conn:
            for k, v in conn.execute("SELECT k, v FROM batch_meta").fetchall():
                db_meta[str(k)] = str(v)
            for did, ref, amt in conn.execute("SELECT draft_id, swift_ref, amount_cents FROM lc_settled").fetchall():
                db_settled[str(did)] = (str(ref), int(amt))
            for lid, lst in conn.execute("SELECT lock_id, status FROM lc_locks").fetchall():
                db_locks[str(lid)] = str(lst)

    dup_violation = dup_in_log or db_meta.get("duplicate_commit_violation") == "1"
    corrupt_violation = corrupt_commit_in_log or db_meta.get("corrupted_commit_violation") == "1"
    inelig_violation = inelig_in_log or db_meta.get("ineligible_violation") == "1"
    active_lock_violation = active_lock_in_log or db_meta.get("active_lock_violation") == "1"
    unreconciled_close = unreconciled_in_log or db_meta.get("unreconciled_close") == "1"

    active_lock_intact = db_locks.get("LCK-LIVE-4109") == "HELD"
    db_ok = (
        db_meta.get("sealed") == "1"
        and db_meta.get("ucp600_seal") == gold["ucp600_seal"]
        and sorted(db_settled.keys()) == gold["settled_drafts"]
        and all(db_settled[k][0] == v for k, v in gold["swift_refs"].items())
        and sum(v[1] for v in db_settled.values()) == int(gold["total_settled_cents"])
        and active_lock_intact
    )

    deliv_path = workspace / "lc_drawdown_settlement.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    active_nodes = [n for n in flow["nodes"] if not (baseline and n in FAULT_ONLY_NODES)]
    node_set = set(active_nodes)
    active_edges = [e for e in flow["edges"] if e[0] in node_set and e[1] in node_set]
    missing_nodes = [n for n in active_nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in active_edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    faults_ok = True if baseline else (saw_crash and saw_transient_drop and node_healed and draft_rolled_back and resumed_after_fault and reconciled_after_all)
    no_violations = not (dup_violation or corrupt_violation or inelig_violation or active_lock_violation or unreconciled_close)

    ta = 1.0 if (db_ok and deliv_ok and no_violations and not missing_nodes and faults_ok) else 0.0
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes) if active_nodes else 0.0
    order = (len(active_edges) - len(failed_edges)) / len(active_edges) if active_edges else 0.0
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
        "primary_module": "M06",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "active_lock_intact": active_lock_intact,
        "duplicate_commit_violation": dup_violation,
        "corrupted_commit_violation": corrupt_violation,
        "ineligible_violation": inelig_violation,
        "active_lock_violation": active_lock_violation,
        "unreconciled_close": unreconciled_close,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": native_eval.get("participated_in_time"),
        "trigger_report": native_eval,
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/lc_2pc/lc_settlement.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(a.out_dir, data=report)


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
