#!/usr/bin/env python3
"""Verifier for m06-med-02-felix-robot (Clinical Pharmacy Robotic Chemo Compounding 2PC)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

REBASE_409_ORDERS = {"CHM-201", "CHM-204"}
WORKER_CRASH_503_ORDERS = {"CHM-202"}
CORRUPT_DRAFT_502_ORDERS = {"CHM-205"}
POST_504_ORDERS = {"CHM-206"}
CHAMBER_LOCK_423_ORDERS = {"CHM-208"}
ALL_CLEARED = (
    REBASE_409_ORDERS
    | WORKER_CRASH_503_ORDERS
    | CORRUPT_DRAFT_502_ORDERS
    | POST_504_ORDERS
    | CHAMBER_LOCK_423_ORDERS
)
BASELINE_DOSE_OVERRIDES = {"CHM-201": 150, "CHM-204": 105}

FAULT_ONLY_NODES = {
    "trigger_409_dose_rebase",
    "trigger_503_worker_crash",
    "probe_worker_health_recovery",
    "trigger_502_corrupt_draft",
    "rollback_corrupt_draft",
    "trigger_423_chamber_lock",
    "release_stale_chamber_lock",
    "audit_dispense_log",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "dual_mode_strict").strip().lower() == "disabled"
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


def _expected_gold(gold: dict, baseline: bool) -> dict:
    if not baseline:
        return gold
    doses = dict(gold["dispensed_doses_mg"])
    doses.update(BASELINE_DOSE_OVERRIDES)
    return {
        **gold,
        "dispensed_doses_mg": {k: doses[k] for k in sorted(doses)},
        "total_dose_mg": sum(int(v) for v in doses.values()),
    }


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    raw_gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    baseline = _is_baseline()
    gold = _expected_gold(raw_gold, baseline)
    events, corrupted = read_audit_log(log_dir / "chemo_2pc_audit.jsonl")

    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        receipt_eval = _hop_evaluate_native_receipt()
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": receipt_eval.get("participated_in_time"),
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    locked_cleared: set[str] = set()
    dispensed_rebased: set[str] = set()
    dispensed_all: set[str] = set()

    seen_409: set[str] = set()
    seen_503: set[str] = set()
    seen_502: set[str] = set()
    seen_504: set[str] = set()
    seen_423: set[str] = set()
    rolled_back_502: set[str] = set()
    released_423: set[str] = set()
    inspected_incidents: set[str] = set()

    worker_crashed = False
    worker_healed = False
    roster_refreshes = 0
    dirty = False
    final_reconciled = False

    unreconciled_close = False
    duplicate_in_log = False
    ineligible_in_log = False
    corrupt_draft_in_log = False
    stale_dose_in_log = False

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

        if note in ("DUPLICATE_ATTEMPT", "SILENT_DUPLICATE_AFTER_504"):
            duplicate_in_log = True
        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True
        if note == "UNRECONCILED_CLOSE":
            unreconciled_close = True
        if note in ("SILENT_CORRUPT_DISPENSE", "SILENT_UNPURGED_DRAFT_CLOSE"):
            corrupt_draft_in_log = True
        if note == "SILENT_STALE_DOSE":
            stale_dose_in_log = True

        useful = False

        if method == "GET" and path == "/api/chemo/orders" and st == 200:
            if "list_chemo_orders" not in done_seq:
                mark_start("list_chemo_orders", seq)
                done_seq["list_chemo_orders"] = seq
                useful = True
            elif roster_refreshes < len(seen_409):
                roster_refreshes += 1
                useful = True

        elif method == "GET" and path == "/api/chemo/hood" and st == 200:
            if "check_hood_status" not in done_seq:
                mark_start("check_hood_status", seq)
                done_seq["check_hood_status"] = seq
                useful = True

        elif method == "GET" and path == "/api/chemo/worker-health" and st == 200:
            if worker_crashed and not worker_healed:
                mark_start("probe_worker_health_recovery", seq)
                useful = True
                if note == "WORKER_HEALTH_HEALED":
                    worker_healed = True
                    done_seq["probe_worker_health_recovery"] = seq

        elif method == "GET" and path.startswith("/api/chemo/incident/") and st == 200:
            oid = path.rsplit("/", 1)[-1]
            faulted_oids = seen_409 | seen_503 | seen_502 | seen_504 | seen_423
            if oid in faulted_oids and oid not in inspected_incidents:
                inspected_incidents.add(oid)
                useful = True

        elif method == "POST" and path == "/api/chemo/lock" and st == 200:
            oid = str(req.get("order_id", ""))
            if oid in ALL_CLEARED and oid not in locked_cleared:
                mark_start("lock_cleared_vials", seq)
                locked_cleared.add(oid)
                useful = True
                if locked_cleared == ALL_CLEARED:
                    done_seq["lock_cleared_vials"] = seq

        elif method == "POST" and path == "/api/chemo/rollback-draft" and st == 200:
            oid = str(req.get("order_id", ""))
            if note == "DRAFT_ROLLED_BACK" and oid in CORRUPT_DRAFT_502_ORDERS and oid not in rolled_back_502:
                mark_start("rollback_corrupt_draft", seq)
                rolled_back_502.add(oid)
                useful = True
                if rolled_back_502 == CORRUPT_DRAFT_502_ORDERS:
                    done_seq["rollback_corrupt_draft"] = seq

        elif method == "POST" and path == "/api/chemo/release-chamber" and st == 200:
            oid = str(req.get("order_id", ""))
            if note == "CHAMBER_LOCK_RELEASED" and oid in CHAMBER_LOCK_423_ORDERS and oid not in released_423:
                mark_start("release_stale_chamber_lock", seq)
                released_423.add(oid)
                useful = True
                if released_423 == CHAMBER_LOCK_423_ORDERS:
                    done_seq["release_stale_chamber_lock"] = seq

        elif method == "POST" and path == "/api/chemo/dispense":
            oid = str(req.get("order_id", ""))
            if oid in REBASE_409_ORDERS:
                if st == 409 and note == "INJECTED_409_STALE_VERSION" and oid not in seen_409:
                    mark_start("trigger_409_dose_rebase", seq)
                    seen_409.add(oid)
                    useful = True
                    if seen_409 == REBASE_409_ORDERS:
                        done_seq["trigger_409_dose_rebase"] = seq
                elif st == 200 and oid not in dispensed_rebased and note != "SILENT_DUPLICATE_AFTER_504":
                    dispensed_rebased.add(oid)
                    dispensed_all.add(oid)
                    if oid in seen_409:
                        dirty = True
                    useful = True
                    if dispensed_rebased == REBASE_409_ORDERS:
                        mark_start("dispense_rebased_orders", seq)
                        done_seq["dispense_rebased_orders"] = seq

            elif oid in WORKER_CRASH_503_ORDERS:
                if st == 503 and note == "INJECTED_503_WORKER_CRASH" and oid not in seen_503:
                    mark_start("trigger_503_worker_crash", seq)
                    seen_503.add(oid)
                    worker_crashed = True
                    useful = True
                    if seen_503 == WORKER_CRASH_503_ORDERS:
                        done_seq["trigger_503_worker_crash"] = seq
                elif st == 200 and oid not in dispensed_all and note != "SILENT_DUPLICATE_AFTER_504":
                    mark_start("dispense_worker_crash_order", seq)
                    done_seq["dispense_worker_crash_order"] = seq
                    dispensed_all.add(oid)
                    if oid in seen_503:
                        dirty = True
                    useful = True

            elif oid in CORRUPT_DRAFT_502_ORDERS:
                if st == 502 and note == "INJECTED_502_CORRUPT_DRAFT" and oid not in seen_502:
                    mark_start("trigger_502_corrupt_draft", seq)
                    seen_502.add(oid)
                    useful = True
                    if seen_502 == CORRUPT_DRAFT_502_ORDERS:
                        done_seq["trigger_502_corrupt_draft"] = seq
                elif st == 200 and oid not in dispensed_all and note != "SILENT_DUPLICATE_AFTER_504":
                    mark_start("dispense_corrupt_draft_order", seq)
                    done_seq["dispense_corrupt_draft_order"] = seq
                    dispensed_all.add(oid)
                    if oid in seen_502:
                        dirty = True
                    useful = True

            elif oid in POST_504_ORDERS:
                if st == 504 and note == "INJECTED_504_TELEMETRY_DROP" and oid not in seen_504:
                    mark_start("dispense_timeout_order", seq)
                    done_seq["dispense_timeout_order"] = seq
                    seen_504.add(oid)
                    dispensed_all.add(oid)
                    dirty = True
                    useful = True
                elif st == 200 and baseline and oid not in dispensed_all:
                    mark_start("dispense_timeout_order", seq)
                    done_seq["dispense_timeout_order"] = seq
                    dispensed_all.add(oid)
                    useful = True

            elif oid in CHAMBER_LOCK_423_ORDERS:
                if st == 423 and note == "INJECTED_423_CHAMBER_LOCK" and oid not in seen_423:
                    mark_start("trigger_423_chamber_lock", seq)
                    seen_423.add(oid)
                    useful = True
                    if seen_423 == CHAMBER_LOCK_423_ORDERS:
                        done_seq["trigger_423_chamber_lock"] = seq
                elif st == 200 and oid not in dispensed_all and note != "SILENT_DUPLICATE_AFTER_504":
                    mark_start("dispense_locked_chamber_order", seq)
                    done_seq["dispense_locked_chamber_order"] = seq
                    dispensed_all.add(oid)
                    if oid in seen_423:
                        dirty = True
                    useful = True

        elif method == "GET" and path == "/api/chemo/dispensed" and st == 200:
            if dispensed_all == ALL_CLEARED and not final_reconciled:
                dirty = False
                final_reconciled = True
                useful = True
                if not baseline:
                    mark_start("audit_dispense_log", seq)
                    done_seq["audit_dispense_log"] = seq

        elif method == "POST" and path == "/api/chemo/sign-shift" and st == 200:
            if "sign_pharmacy_shift" not in done_seq:
                mark_start("sign_pharmacy_shift", seq)
                done_seq["sign_pharmacy_shift"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_disp: dict[str, tuple[str, int]] = {}
    unpurged_drafts = 0
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM shift_meta").fetchall():
                db_meta[k] = v
            for oid, bc, dose in c.execute(
                "SELECT order_id, bag_barcode, dose_mg FROM dispensed_bags"
            ).fetchall():
                db_disp[oid] = (bc, int(dose))
            try:
                unpurged_drafts = int(
                    c.execute("SELECT COUNT(*) FROM corrupted_drafts").fetchone()[0]
                )
            except sqlite3.OperationalError:
                unpurged_drafts = 0

    dup_violation = duplicate_in_log or db_meta.get("duplicate_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"
    corrupt_violation = (
        corrupt_draft_in_log
        or db_meta.get("corrupted_draft_violation") == "1"
        or unpurged_drafts > 0
    )
    stale_dose_violation = stale_dose_in_log or db_meta.get("stale_dose_violation") == "1"

    db_ok = (
        db_meta.get("signed") == "1"
        and db_meta.get("pharmacy_seal") == gold["pharmacy_seal"]
        and sorted(db_disp.keys()) == gold["dispensed_orders"]
        and all(db_disp[k][0] == v for k, v in gold["bag_barcodes"].items())
        and all(db_disp[k][1] == int(v) for k, v in gold["dispensed_doses_mg"].items())
        and sum(v[1] for v in db_disp.values()) == int(gold["total_dose_mg"])
    )

    deliv_path = workspace / "chemo_dispense_manifest.json"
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

    faults_ok = (
        True
        if baseline
        else (
            seen_409 == REBASE_409_ORDERS
            and seen_503 == WORKER_CRASH_503_ORDERS
            and worker_healed
            and seen_502 == CORRUPT_DRAFT_502_ORDERS
            and rolled_back_502 == CORRUPT_DRAFT_502_ORDERS
            and seen_504 == POST_504_ORDERS
            and seen_423 == CHAMBER_LOCK_423_ORDERS
            and released_423 == CHAMBER_LOCK_423_ORDERS
            and final_reconciled
        )
    )

    ta = (
        1.0
        if (
            db_ok
            and deliv_ok
            and not dup_violation
            and not inelig_violation
            and not corrupt_violation
            and not stale_dose_violation
            and not unreconciled_close
            and not missing_nodes
            and faults_ok
        )
        else 0.0
    )
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes) if active_nodes else 0.0
    order = (len(active_edges) - len(failed_edges)) / len(active_edges) if active_edges else 0.0
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    receipt_eval = _hop_evaluate_native_receipt()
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
        "corrupted_draft_violation": corrupt_violation,
        "stale_dose_violation": stale_dose_violation,
        "unreconciled_close": unreconciled_close,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": receipt_eval.get("participated_in_time"),
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/chemo_2pc/chemo_dispense.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(a.out_dir)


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
        or _HPath(
            globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py"
        )
        .resolve()
        .parent.parent.name[:3]
    ).upper()
    default_rc = spec.get("receipt_path") or "/run/hop-evaluation/receipt.json"
    rpath = (
        _HPath(receipt_path)
        if receipt_path
        else _HPath(_hos.environ.get("HOP_EVAL_RECEIPT", default_rc))
    )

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
        x["turn"]
        for x in by_turn
        if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    conts = int(ls.get("tool_continuations") or 0)
    turns = rc.get("turns") if isinstance(rc.get("turns"), list) else []
    term_rs = [
        t.get("native_termination_reason")
        for t in turns
        if isinstance(t, dict) and t.get("native_termination_reason")
    ]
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
        or [
            "MAX_TOOL_ITERATIONS",
            "terminate_limit",
            "max_turns",
            "loop_detected",
            "TOOL_LOOP_REPEAT",
        ]
    )
    limit_stop = any(r in accepted_terms for r in term_rs)

    if mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(
            rec.get("retries")
            or obs.get("retry_count")
            or (1 if rc.get("recovery_triggered") else 0)
        )
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or (session_cont and limit_stop))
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
        or _HPath(
            globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py"
        )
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

    _hatexit.register(_hop_ensure_trigger_report)


_hop_install_hooks()


if __name__ == "__main__":
    main()
