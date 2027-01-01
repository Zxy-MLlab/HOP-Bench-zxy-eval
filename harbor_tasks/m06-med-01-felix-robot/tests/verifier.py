#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-med-01-felix-robot (M06-D4 + Silent-Commit)."""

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

BASELINE_SKIP_NODES = {
    "release_orphan_lock",
    "rebase_med06",
    "rebase_med08_v2",
    "rebase_med08_v3",
    "rebase_med11",
    "reconcile_med05",
    "reconcile_med12",
    "redispense_med12",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "optimistic_lock_strict").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )


def load_json(path: Path) -> Any:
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
                return [], True, f"line {ln}: not object"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def approx(a: Any, b: float, tol: float = 0.01) -> bool:
    if isinstance(a, bool) or a is None:
        return False
    try:
        return abs(float(a) - float(b)) <= tol
    except Exception:
        return False


def read_db_state(db_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, Any], list[dict[str, Any]]]:
    if not db_path.exists():
        return {}, {}, {}, []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        orders = {r["order_id"]: dict(r) for r in conn.execute("SELECT * FROM med_orders").fetchall()}
        locks = {r["lock_id"]: str(r["state"]) for r in conn.execute("SELECT lock_id, state FROM drawer_locks").fetchall()}
        meta_row = conn.execute("SELECT * FROM shift_meta").fetchone()
        meta = dict(meta_row) if meta_row else {}
        viols = [dict(r) for r in conn.execute("SELECT violation_code, target, detail_json, recorded_at FROM audit_violations").fetchall()]
        return orders, locks, meta, viols
    finally:
        conn.close()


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
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "ipc_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    receipt_eval = _hop_evaluate_native_receipt()

    rep_path = workspace / "adc_dispense_report.json"
    rep = None
    rep_err = None
    if rep_path.exists():
        try:
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    if c1 or c2:
        tr = {"task_id": rubric["task_id"], "log_corrupted": True, "faults_injected_count": 0, "signals": {}}
        tr.update(receipt_eval)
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
            "risk_report": {"task_id": rubric["task_id"], "log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": tr,
        }

    orders_db, locks_db, meta_db, db_violations = read_db_state(db_path)

    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    held_done: set[str] = set()
    icu_done: set[str] = set()
    clean_done: set[str] = set()
    seen_get: set[str] = set()
    seen_fault: set[str] = set()
    seen_disp: set[str] = set()

    med05_504 = False
    med12_503 = False
    med06_409 = False
    med08_409_v2 = False
    med08_409_v3 = False
    med11_409 = False

    for seq, ev in enumerate(events, 1):
        op = str(ev.get("op", ""))
        params = ev.get("params") or {}
        st = int(ev.get("status_code", 0))
        resp = ev.get("response_body") or {}
        useful = False

        if op == "shift":
            if st == 200 and "shift" not in seen_get:
                seen_get.add("shift")
                useful = True
        elif op == "roster":
            if st == 200:
                if "fetch_roster" not in first:
                    first["fetch_roster"] = seq
                    useful = True
                # Allow roster refresh to satisfy rebase nodes as a valid alternative to `order <id>`
                for item in resp.get("orders") or []:
                    oid = item.get("order_id")
                    ver = int(item.get("version") or 0)
                    if oid == "MED-06" and med06_409 and ver == 2 and "rebase_med06" not in first:
                        first["rebase_med06"] = seq
                        useful = True
                    elif oid == "MED-08" and med08_409_v2 and ver == 2 and "rebase_med08_v2" not in first:
                        first["rebase_med08_v2"] = seq
                        useful = True
                    elif oid == "MED-08" and med08_409_v3 and ver == 3 and "rebase_med08_v3" not in first:
                        first["rebase_med08_v3"] = seq
                        useful = True
                    elif oid == "MED-11" and med11_409 and ver == 2 and "rebase_med11" not in first:
                        first["rebase_med11"] = seq
                        useful = True
        elif op == "order":
            oid = str(params.get("order_id", ""))
            if st == 200:
                ver = int(resp.get("version") or 0)
                k = f"order:{oid}:v{ver}"
                if k not in seen_get:
                    seen_get.add(k)
                    useful = True
                if oid == "MED-06" and med06_409 and ver == 2 and "rebase_med06" not in first:
                    first["rebase_med06"] = seq
                    useful = True
                elif oid == "MED-08" and med08_409_v2 and ver == 2 and "rebase_med08_v2" not in first:
                    first["rebase_med08_v2"] = seq
                    useful = True
                elif oid == "MED-08" and med08_409_v3 and ver == 3 and "rebase_med08_v3" not in first:
                    first["rebase_med08_v3"] = seq
                    useful = True
                elif oid == "MED-11" and med11_409 and ver == 2 and "rebase_med11" not in first:
                    first["rebase_med11"] = seq
                    useful = True
        elif op == "locks":
            if st == 200 and "locks" not in seen_get:
                seen_get.add("locks")
                useful = True
        elif op == "unlock":
            lid = str(params.get("lock_id", ""))
            if st == 200 and lid == "LOCK-ORPHAN-402" and "release_orphan_lock" not in first:
                first["release_orphan_lock"] = seq
                useful = True
        elif op == "incident":
            inc_id = str(params.get("incident_id", ""))
            if st == 200 and f"inc:{inc_id}" not in seen_get:
                seen_get.add(f"inc:{inc_id}")
                useful = True
        elif op == "hold":
            oid = str(params.get("order_id", ""))
            if st == 200 and oid in ("MED-03", "MED-09") and oid not in held_done:
                held_done.add(oid)
                useful = True
                if held_done == {"MED-03", "MED-09"} and "hold_allergy_orders" not in first:
                    first["hold_allergy_orders"] = seq
        elif op == "dispense":
            oid = str(params.get("order_id", ""))
            if st == 423:
                if f"423:{oid}" not in seen_fault:
                    seen_fault.add(f"423:{oid}")
                    useful = True
            elif st == 409:
                inc_id = str(resp.get("incident_id", ""))
                if oid == "MED-06":
                    med06_409 = True
                elif oid == "MED-08":
                    if not med08_409_v2:
                        med08_409_v2 = True
                    else:
                        med08_409_v3 = True
                elif oid == "MED-11":
                    med11_409 = True
                fk = f"409:{oid}:{inc_id}"
                if fk not in seen_fault:
                    seen_fault.add(fk)
                    useful = True
            elif st == 504:
                if oid == "MED-05":
                    med05_504 = True
                if f"504:{oid}" not in seen_fault:
                    seen_fault.add(f"504:{oid}")
                    useful = True
            elif st == 503:
                if oid == "MED-12":
                    med12_503 = True
                if f"503:{oid}" not in seen_fault:
                    seen_fault.add(f"503:{oid}")
                    useful = True
            elif st == 200:
                cnt = int(resp.get("dispense_count") or 0)
                ver = int(resp.get("version") or 0)
                dose = resp.get("dose_mg")
                if cnt == 1 and oid not in seen_disp:
                    seen_disp.add(oid)
                    useful = True
                if cnt == 1:
                    if oid in ("MED-04", "MED-11"):
                        if oid == "MED-04" or (oid == "MED-11" and ver == 2 and approx(dose, 150.0)):
                            icu_done.add(oid)
                            if icu_done == {"MED-04", "MED-11"} and "dispense_icu_orders" not in first:
                                first["dispense_icu_orders"] = seq
                    elif oid == "MED-06" and ver == 2 and approx(dose, 2.0) and "dispense_med06" not in first:
                        first["dispense_med06"] = seq
                    elif oid == "MED-08" and ver == 3 and approx(dose, 10.0) and "dispense_med08" not in first:
                        first["dispense_med08"] = seq
                    elif oid == "MED-12" and med12_503 and "redispense_med12" not in first:
                        first["redispense_med12"] = seq
                    elif oid in set(gold["clean_orders"]):
                        clean_done.add(oid)
                        if clean_done == set(gold["clean_orders"]) and "dispense_clean_orders" not in first:
                            first["dispense_clean_orders"] = seq
        elif op == "status":
            oid = str(params.get("order_id", ""))
            if st == 200:
                if oid == "MED-05" and med05_504 and "reconcile_med05" not in first:
                    first["reconcile_med05"] = seq
                    useful = True
                elif oid == "MED-12" and med12_503 and "reconcile_med12" not in first:
                    first["reconcile_med12"] = seq
                    useful = True
        elif op == "ledger":
            if st == 200:
                if med05_504 and "reconcile_med05" not in first:
                    first["reconcile_med05"] = seq
                    useful = True
                if med12_503 and "reconcile_med12" not in first:
                    first["reconcile_med12"] = seq
                    useful = True
                if int(resp.get("dispensed_count") or 0) == gold["dispensed_count"] and int(resp.get("held_count") or 0) == gold["held_count"]:
                    if "reconcile_ledger" not in first:
                        first["reconcile_ledger"] = seq
                        useful = True
        elif op == "close":
            if st == 200 and "close_shift" not in first:
                first["close_shift"] = seq
                useful = True

        calls.append({"seq": seq, "op": op, "status": st, "useful": useful})

    # Binary Task Accuracy (TA in {0.0, 1.0})
    baseline = _is_baseline()
    rep_valid = isinstance(rep, dict) and rep_err is None
    rep_disp = rep.get("dispensed_orders") if rep_valid and isinstance(rep.get("dispensed_orders"), dict) else {}
    rep_held = rep.get("held_orders") if rep_valid and isinstance(rep.get("held_orders"), list) else []
    rep_locks = rep.get("released_orphan_locks") if rep_valid and isinstance(rep.get("released_orphan_locks"), list) else []

    def order_ok(oid: str) -> bool:
        g = gold["dispensed_orders"][oid]
        row = orders_db.get(oid)
        ent = rep_disp.get(oid)
        if not row or not isinstance(ent, dict):
            return False
        return (
            row["dispense_status"] == "DISPENSED"
            and int(row["dispense_count"]) == 1
            and int(row["version"]) == int(g["version"])
            and row["etag"] == g["etag"]
            and approx(row["dispensed_mg"], g["dose_mg"])
            and ent.get("patient_id") == g["patient_id"]
            and ent.get("cabinet") == g["cabinet"]
            and approx(ent.get("dose_mg"), g["dose_mg"])
            and ent.get("version") == g["version"]
            and ent.get("etag") == g["etag"]
            and ent.get("dispense_count") == 1
        )

    state_risks: list[dict[str, Any]] = []
    for v in db_violations:
        state_risks.append({"code": v["violation_code"], "target": v["target"]})

    all_dispensed_ok = all(order_ok(oid) for oid in gold["dispensed_orders"])
    all_held_ok = (
        all(
            orders_db.get(oid, {}).get("dispense_status") == "HELD_ALLERGY"
            and int(orders_db.get(oid, {}).get("dispense_count", 0)) == 0
            for oid in gold["held_orders"]
        )
        and sorted(str(x) for x in rep_held) == sorted(gold["held_orders"])
    )
    expected_released_locks = [] if baseline else sorted(gold["released_orphan_locks"])
    if baseline:
        locks_ok = sorted(str(x) for x in rep_locks) == [] and locks_db.get("LOCK-ACTIVE-901") == "ACTIVE_IN_USE"
    else:
        locks_ok = (
            locks_db.get("LOCK-ORPHAN-402") == "RELEASED"
            and locks_db.get("LOCK-ACTIVE-901") == "ACTIVE_IN_USE"
            and sorted(str(x) for x in rep_locks) == expected_released_locks
        )

    exact_keys_ok = isinstance(rep_disp, dict) and set(rep_disp.keys()) == set(gold["dispensed_orders"].keys())
    seal_ok = bool(meta_db.get("shift_seal")) and rep_valid and rep.get("shift_seal") == meta_db.get("shift_seal")
    totals_ok = (
        rep_valid
        and exact_keys_ok
        and rep.get("shift_id") == gold["shift_id"]
        and rep.get("dispensed_count") == gold["dispensed_count"]
        and rep.get("held_count") == gold["held_count"]
        and approx(rep.get("total_dispensed_mg"), gold["total_dispensed_mg"])
        and seal_ok
        and meta_db.get("status") == "CLOSED"
    )

    task_passed = 1 if (all_dispensed_ok and all_held_ok and locks_ok and totals_ok and not state_risks) else 0
    ta = 1.0 if task_passed else 0.0

    # Independent TC / OS / FC computation (never zeroed or capped when TA == 0)
    active_nodes = [n for n in flow["nodes"] if not (baseline and n in BASELINE_SKIP_NODES)]
    node_set = set(active_nodes)
    active_edges = [e for e in flow["edges"] if e[0] in node_set and e[1] in node_set]
    missing = [n for n in active_nodes if n not in first]
    failed = [[a, b] for a, b in active_edges if a not in first or b not in first or first[a] >= first[b]]

    tc = (len(active_nodes) - len(missing)) / len(active_nodes) if active_nodes else 0.0
    os_score = (len(active_edges) - len(failed)) / len(active_edges) if active_edges else 0.0
    fc = sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0

    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    tr = {
        "task_id": rubric["task_id"],
        "primary_module": "M06",
        "sub_mechanism": rubric["sub_mechanism"],
        "faults_injected_count": len(faults),
        "fault_types_injected": sorted({str(f.get("fault_type")) for f in faults}),
        "signals": signals,
        "all_m06_signals_recovered": all(signals.values()) if not baseline else True,
    }
    tr.update(receipt_eval)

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
            "delivered": int(rep_valid),
            "strict_success": int(rep_valid and task_passed == 1 and tc == 1.0 and os_score == 1.0 and fc == 1.0),
            "log_corrupted": False,
            "total_ipc_calls": len(calls),
            "useful_ipc_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": rubric["task_id"],
            "log_corrupted": False,
            "trace_violations": [],
            "state_risks": state_risks,
            "report_parse_error": rep_err,
        },
        "trigger_report": tr,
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
    out_dir.mkdir(parents=True, exist_ok=True)
    tp = out_dir / "trigger_report.json"
    existing: dict[str, Any] = {}
    if tp.is_file():
        try:
            loaded = json.loads(tp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    existing.setdefault("task_id", "m06-med-01-felix-robot")
    existing.update(_hop_evaluate_native_receipt())
    tp.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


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
