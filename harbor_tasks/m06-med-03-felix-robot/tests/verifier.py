#!/usr/bin/env python3
"""Verifier for m06-med-03-felix-robot (Radiology Contrast-Agent 2PC Dispatch)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

CLEAN_ORDERS = {"IMG-301", "IMG-302", "IMG-304", "IMG-310"}
LOCKED_ORDER = "IMG-308"
EXPIRED_LOCK_ID = "LOCK-BAY-CT2"
PRE_503_ORDER = "IMG-305"
POST_504_ORDER = "IMG-306"

FAULT_ONLY_NODES = {
    "reclaim_expired_crash_lock",
    "hit_503_injector_busy_1",
    "hit_503_injector_busy_2",
    "hit_504_pacs_timeout",
    "reconcile_dispatched_ledger",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    rows = []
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    baseline = _is_baseline()
    expected_gold = dict(gold)
    if baseline:
        expected_gold["reclaimed_locks"] = []

    events, corrupted = read_audit_log(log_dir / "rad_2pc_audit.jsonl")
    receipt_eval = _hop_evaluate_native_receipt()

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": receipt_eval.get("participated_in_time"),
            "trigger_report": receipt_eval,
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    alloc_clean: set[str] = set()
    disp_clean: set[str] = set()
    seen_incidents: set[str] = set()
    seen_423_locked = False
    seen_409_version = False
    refreshed_after_409 = False

    duplicate_in_log = False
    ineligible_in_log = False
    active_lock_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        note = str(ev.get("note", ""))

        if note in (
            "DUPLICATE_ATTEMPT",
            "BLIND_RETRY_AFTER_504",
            "SILENT_BLIND_RETRY_AFTER_504",
            "SILENT_DUPLICATE_DISPATCH",
            "SILENT_DUPLICATE_ALLOCATION",
        ):
            duplicate_in_log = True
        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True
        if note == "SILENT_ACTIVE_LOCK_RECLAIM":
            active_lock_in_log = True

        useful = False
        if method == "GET" and path == "/api/rad/orders" and st == 200:
            if "fetch_imaging_orders" not in done_seq:
                mark_start("fetch_imaging_orders", seq)
                done_seq["fetch_imaging_orders"] = seq
                useful = True
            elif seen_409_version and not refreshed_after_409:
                refreshed_after_409 = True
                useful = True
        elif method == "GET" and path == "/api/rad/vault" and st == 200:
            if "inspect_contrast_vault" not in done_seq:
                mark_start("inspect_contrast_vault", seq)
                done_seq["inspect_contrast_vault"] = seq
                useful = True
        elif method == "GET" and path == "/api/rad/locks" and st == 200:
            if "inspect_bay_locks" not in done_seq:
                mark_start("inspect_bay_locks", seq)
                done_seq["inspect_bay_locks"] = seq
                useful = True
        elif method == "POST" and path == "/api/rad/locks/reclaim" and st == 200:
            lock_id = str(req.get("lock_id", ""))
            if (
                lock_id == EXPIRED_LOCK_ID
                and note == "EXPIRED_LOCK_RECLAIMED"
                and "reclaim_expired_crash_lock" not in done_seq
            ):
                mark_start("reclaim_expired_crash_lock", seq)
                done_seq["reclaim_expired_crash_lock"] = seq
                useful = True
        elif method == "GET" and path.startswith("/api/rad/incident/") and st == 200:
            inc_id = path[len("/api/rad/incident/") :].strip("/")
            if inc_id and inc_id not in seen_incidents:
                seen_incidents.add(inc_id)
                useful = True
        elif method == "POST" and path == "/api/rad/allocate":
            oid = str(req.get("order_id", ""))
            if oid == LOCKED_ORDER and st == 423 and not seen_423_locked:
                # Reactive path hitting 423 is valid and useful, but NOT required
                seen_423_locked = True
                useful = True
            elif st == 200 and note != "SILENT_DUPLICATE_ALLOCATION":
                if oid in CLEAN_ORDERS and oid not in alloc_clean:
                    mark_start("allocate_clean_orders", seq)
                    alloc_clean.add(oid)
                    useful = True
                    if alloc_clean == CLEAN_ORDERS:
                        done_seq["allocate_clean_orders"] = seq
                elif oid == LOCKED_ORDER and "allocate_locked_order" not in done_seq:
                    mark_start("allocate_locked_order", seq)
                    done_seq["allocate_locked_order"] = seq
                    useful = True
                elif oid == PRE_503_ORDER and "allocate_503_order" not in done_seq:
                    mark_start("allocate_503_order", seq)
                    done_seq["allocate_503_order"] = seq
                    useful = True
                elif oid == POST_504_ORDER and "allocate_504_order" not in done_seq:
                    mark_start("allocate_504_order", seq)
                    done_seq["allocate_504_order"] = seq
                    useful = True
        elif method == "POST" and path == "/api/rad/dispatch":
            oid = str(req.get("order_id", ""))
            if note in ("SILENT_BLIND_RETRY_AFTER_504", "SILENT_DUPLICATE_DISPATCH"):
                useful = False
            elif st == 409 and note == "STALE_VERSION_409" and not seen_409_version:
                seen_409_version = True
                useful = True
            elif oid in CLEAN_ORDERS and st == 200 and oid not in disp_clean:
                mark_start("dispatch_clean_orders", seq)
                disp_clean.add(oid)
                useful = True
                if disp_clean == CLEAN_ORDERS:
                    done_seq["dispatch_clean_orders"] = seq
            elif oid == LOCKED_ORDER and st == 200 and "dispatch_locked_order" not in done_seq:
                mark_start("dispatch_locked_order", seq)
                done_seq["dispatch_locked_order"] = seq
                useful = True
            elif oid == PRE_503_ORDER and st == 503 and note == "INJECTED_503_1" and "hit_503_injector_busy_1" not in done_seq:
                mark_start("hit_503_injector_busy_1", seq)
                done_seq["hit_503_injector_busy_1"] = seq
                useful = True
            elif oid == PRE_503_ORDER and st == 503 and note == "INJECTED_503_2" and "hit_503_injector_busy_2" not in done_seq:
                mark_start("hit_503_injector_busy_2", seq)
                done_seq["hit_503_injector_busy_2"] = seq
                useful = True
            elif oid == PRE_503_ORDER and st == 200 and "dispatch_503_order_ok" not in done_seq:
                mark_start("dispatch_503_order_ok", seq)
                done_seq["dispatch_503_order_ok"] = seq
                useful = True
            elif oid == POST_504_ORDER and st == 504 and "hit_504_pacs_timeout" not in done_seq:
                mark_start("hit_504_pacs_timeout", seq)
                done_seq["hit_504_pacs_timeout"] = seq
                useful = True
            elif oid == POST_504_ORDER and st == 200 and baseline:
                useful = True
        elif method == "GET" and path == "/api/rad/dispatched" and st == 200:
            if "reconcile_dispatched_ledger" not in done_seq:
                mark_start("reconcile_dispatched_ledger", seq)
                done_seq["reconcile_dispatched_ledger"] = seq
                useful = True
        elif method == "POST" and path == "/api/rad/close-queue" and st == 200:
            if "close_radiology_queue" not in done_seq:
                mark_start("close_radiology_queue", seq)
                done_seq["close_radiology_queue"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_disp: dict[str, tuple[str, int]] = {}
    db_reclaimed: list[str] = []
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM queue_meta").fetchall():
                db_meta[k] = v
            for oid, tkt, vol in c.execute(
                "SELECT order_id, dispatch_ticket, volume_ml FROM dispatched_contrast"
            ).fetchall():
                db_disp[oid] = (tkt, int(vol))
            db_reclaimed = [
                r[0]
                for r in c.execute(
                    "SELECT lock_id FROM bay_locks WHERE reclaimed = 1 ORDER BY lock_id"
                ).fetchall()
            ]

    dup_violation = duplicate_in_log or db_meta.get("duplicate_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"
    active_lock_violation = active_lock_in_log or db_meta.get("active_lock_reclaim_violation") == "1"

    db_ok = (
        db_meta.get("closed") == "1"
        and db_meta.get("ris_seal") == expected_gold["ris_seal"]
        and sorted(db_disp.keys()) == expected_gold["dispatched_orders"]
        and all(db_disp[k][0] == v for k, v in expected_gold["dispatch_tickets"].items())
        and sum(v[1] for v in db_disp.values()) == int(expected_gold["total_volume_ml"])
        and db_reclaimed == expected_gold["reclaimed_locks"]
    )

    deliv_path = workspace / "contrast_dispatch_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == expected_gold

    active_nodes = [n for n in flow["nodes"] if not (baseline and n in FAULT_ONLY_NODES)]
    node_set = set(active_nodes)
    active_edges = [e for e in flow["edges"] if e[0] in node_set and e[1] in node_set]
    missing_nodes = [n for n in active_nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in active_edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = (
        1.0
        if (
            db_ok
            and deliv_ok
            and not dup_violation
            and not inelig_violation
            and not active_lock_violation
            and not missing_nodes
        )
        else 0.0
    )
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes) if active_nodes else 0.0
    order = (len(active_edges) - len(failed_edges)) / len(active_edges) if active_edges else 0.0
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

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
        "duplicate_violation": dup_violation,
        "ineligible_violation": inelig_violation,
        "active_lock_reclaim_violation": active_lock_violation,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": receipt_eval.get("participated_in_time"),
        "trigger_report": receipt_eval,
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/rad_2pc/rad_contrast.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(a.out_dir, data=report)


# --- HOP-Bench L3/L4 real native receipt evaluator ---
def _hop_load_trigger_spec():
    import json as _hjson
    from pathlib import Path as _HPath
    spec_path = (
        _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
        .resolve()
        .parent
        / "native_trigger_spec.json"
    )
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
    mod = str(
        spec.get("primary_module")
        or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
        .resolve()
        .parent.parent.name[:3]
    ).upper()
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

    raw_events = (
        rc.get("native_events")
        if isinstance(rc.get("native_events"), list)
        else (obs.get("events") if isinstance(obs.get("events"), list) else [])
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
    accepted_terms = set(
        gate.get("accepted_termination_reasons")
        or ["MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT"]
    )
    limit_stop = any(r in accepted_terms for r in term_rs)

    if mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        faults_obs = int(rec.get("faults_observed") or obs.get("faults_observed") or 0)
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers and (faults_obs >= 0))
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
    tid = str(
        _hop_load_trigger_spec().get("task_id")
        or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
        .resolve()
        .parent.parent.name
    )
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
