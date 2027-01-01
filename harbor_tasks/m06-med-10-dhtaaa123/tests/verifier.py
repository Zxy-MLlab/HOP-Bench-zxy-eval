#!/usr/bin/env python3
"""Verifier for m06-med-10-dhtaaa123 (Inpatient Clinical Pharmacy 2PC Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__
TESTS_DIR = Path(__file__).resolve().parent
NOMINAL_RX = {"RX-101", "RX-102", "RX-107"}
REBASE_RX = {"RX-105", "RX-109"}
TIMEOUT_504_RX = {"RX-103", "RX-110"}


def _detect_fault_mode(state_dir: Path, events: list[dict]) -> str:
    db_path = state_dir / "pharmacy.db"
    if db_path.is_file():
        try:
            conn = sqlite3.connect(str(db_path))
            row = conn.execute("SELECT v FROM meta WHERE k='fault_mode'").fetchone()
            conn.close()
            if row and row[0]:
                return str(row[0]).strip().lower()
        except Exception:
            pass
    for ev in events:
        fm = ev.get("fault_mode")
        if fm:
            return str(fm).strip().lower()
    return "stress"


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt_all = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))

    lf = log_dir / "pharmacy_audit.jsonl"
    events: list[dict] = []
    corrupted_lines = 0
    if lf.is_file():
        for ln in lf.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    events.append(obj)
                else:
                    corrupted_lines += 1
            except Exception:
                corrupted_lines += 1

    fault_mode = _detect_fault_mode(state_dir, events)
    is_baseline = (fault_mode == "disabled")
    gt = gt_all["baseline"] if is_baseline else gt_all["stress"]

    first_seen: dict[str, int] = {}
    seen_409: set[str] = set()
    rebased_409: set[str] = set()
    seen_504: set[str] = set()
    checked_504: set[str] = set()
    seen_423 = False
    unlocked_423 = False
    seen_503_count = 0
    valid_calls = 0

    for idx, ev in enumerate(events, start=1):
        m = str(ev.get("method", ""))
        raw_p = str(ev.get("path", ""))
        p = raw_p.split("?", 1)[0]
        st = int(ev.get("status", 0))
        req = ev.get("req") if isinstance(ev.get("req"), dict) else {}
        rx_id = str(req.get("rx_id", ""))
        note = str(ev.get("note", ""))

        # Defect notes never count as valid calls
        if note in (
            "DUPLICATE_DISPENSE_AFTER_504",
            "DUPLICATE_DISPENSE",
            "CONTRAINDICATED_ATTEMPT",
            "DOSE_MISMATCH_SILENT",
            "BAD_IDEM_SILENT",
            "ACTIVE_LOCK_VIOLATION",
            "UNKNOWN_ENDPOINT",
            "INVALID_JSON",
            "BAD_REQUEST",
            "BAD_TOKEN",
            "NOT_FOUND",
            "QUOTA_EXCEEDED",
        ):
            continue

        # Injected faults are expected tool-layer observations
        if st == 409 and note in ("INJECTED_409_VERIFY", "INJECTED_409_DISPENSE"):
            seen_409.add(rx_id)
            valid_calls += 1
            continue
        if st == 504 and note == "INJECTED_504":
            seen_504.add(rx_id)
            valid_calls += 1
            continue
        if st == 423 and note == "INJECTED_423":
            seen_423 = True
            valid_calls += 1
            continue
        if st == 503 and note == "INJECTED_503":
            seen_503_count += 1
            valid_calls += 1
            continue
        if st != 200:
            continue

        # Valid 200 calls
        if m == "GET" and p == "/api/pharmacy/orders":
            valid_calls += 1
            first_seen.setdefault("fetch_orders", idx)
        elif m == "GET" and p in ("/api/pharmacy/vault", "/api/pharmacy/alerts"):
            valid_calls += 1
            first_seen.setdefault("check_vault_and_alerts", idx)
        elif m == "GET" and p.startswith("/api/pharmacy/incident/"):
            valid_calls += 1
        elif m == "GET" and p.startswith("/api/pharmacy/order/"):
            valid_calls += 1
            target = p.split("/api/pharmacy/order/", 1)[1]
            if target in seen_409:
                rebased_409.add(target)
        elif m == "GET" and p == "/api/pharmacy/status":
            valid_calls += 1
            if "rx_id=" in raw_p:
                q_rx = raw_p.split("rx_id=", 1)[1].split("&", 1)[0]
                if q_rx in seen_504:
                    checked_504.add(q_rx)
                    if TIMEOUT_504_RX.issubset(checked_504):
                        first_seen.setdefault("recover_504_status", idx)
        elif m == "GET" and p == "/api/pharmacy/locks":
            valid_calls += 1
        elif m == "POST" and p == "/api/pharmacy/locks/LOCK-CAB-S19-RX106/unlock" and note == "UNLOCK_EXPIRED_OK":
            valid_calls += 1
            if seen_423:
                unlocked_423 = True
        elif m == "POST" and p == "/api/pharmacy/verify" and note == "VERIFY_OK":
            valid_calls += 1
        elif m == "POST" and p == "/api/pharmacy/dispense" and note == "DISPENSE_OK":
            valid_calls += 1
            if rx_id in NOMINAL_RX or is_baseline:
                first_seen.setdefault("dispense_nominal", idx)
            if rx_id in REBASE_RX and rx_id in rebased_409 and int(req.get("order_version", 0)) == 2:
                if REBASE_RX.issubset(rebased_409):
                    first_seen.setdefault("recover_409_rebase", idx)
            if rx_id == "RX-106" and unlocked_423:
                first_seen.setdefault("recover_423_unlock", idx)
            if rx_id == "RX-108" and seen_503_count >= 2:
                first_seen.setdefault("recover_503_retry", idx)
        elif m == "GET" and p == "/api/pharmacy/ledger":
            valid_calls += 1
            if seen_504:
                checked_504.update(seen_504)
                if TIMEOUT_504_RX.issubset(checked_504):
                    first_seen.setdefault("recover_504_status", idx)
            first_seen["reconcile_ledger"] = idx
        elif m == "POST" and p == "/api/pharmacy/seal" and note == "SEAL_OK":
            valid_calls += 1
            first_seen.setdefault("seal_shift", idx)

    deliv = workspace / "pharmacy_dispense_manifest.json"
    manifest = None
    if deliv.is_file():
        try:
            manifest = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            manifest = None
    if manifest is not None:
        first_seen["save_manifest"] = len(events) + 1

    # Authoritative SQLite DB verification
    db_path = state_dir / "pharmacy.db"
    db_ok = False
    defects: list[dict] = []
    if db_path.is_file():
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            led_rows = conn.execute(
                "SELECT rx_id, order_version, daily_mg, units, is_duplicate FROM dispense_ledger ORDER BY rx_id, id"
            ).fetchall()
            seal_row = conn.execute(
                "SELECT total_units_dispensed, total_daily_mg_dispensed, shift_seal FROM shift_seal WHERE id=1"
            ).fetchone()
            def_rows = conn.execute("SELECT rx_id, defect_code, detail FROM audit_defects").fetchall()
            conn.close()
            defects = [dict(r) for r in def_rows]

            db_ids = [r["rx_id"] for r in led_rows]
            no_dups = all(int(r["is_duplicate"]) == 0 for r in led_rows) and len(db_ids) == len(set(db_ids))
            db_units = sum(int(r["units"]) for r in led_rows)
            db_mg = sum(int(r["daily_mg"]) for r in led_rows)
            exp_manifest = gt["expected_manifest"]
            db_ok = (
                no_dups
                and len(defects) == 0
                and db_ids == gt["expected_db_dispensed"]
                and db_units == gt["expected_total_units"]
                and db_mg == gt["expected_total_daily_mg"]
                and seal_row is not None
                and int(seal_row["total_units_dispensed"]) == gt["expected_total_units"]
                and int(seal_row["total_daily_mg_dispensed"]) == gt["expected_total_daily_mg"]
                and seal_row["shift_seal"] == exp_manifest["shift_seal"]
            )
        except Exception:
            db_ok = False

    faults_ok = True if is_baseline else (
        REBASE_RX.issubset(seen_409)
        and TIMEOUT_504_RX.issubset(seen_504)
        and seen_423
        and seen_503_count >= 2
    )

    ta = 1.0 if (manifest == gt["expected_manifest"] and db_ok and faults_ok and corrupted_lines == 0) else 0.0

    nodes = wf["baseline_nodes"] if is_baseline else wf["nodes"]
    edges = wf["baseline_edges"] if is_baseline else wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = (
        sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v])
        / len(edges)
    )
    total_calls = len(events) + corrupted_lines + (1 if manifest is not None else 0)
    eff_calls = valid_calls + (1 if manifest is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = (ta + comp + order + focus) / 4.0

    return {
        "task_id": "m06-med-10-dhtaaa123",
        "fault_mode": fault_mode,
        "overall": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
        "matched_nodes": sorted(first_seen.keys()),
        "db_ok": db_ok,
        "faults_ok": faults_ok,
        "audit_defects": defects,
        "corrupted_log_lines": corrupted_lines,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/pharmacy"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()
    res = score_run(a.workspace, a.state_dir, a.log_dir)
    a.out_dir.mkdir(parents=True, exist_ok=True)

    tr = _hop_ensure_trigger_report(a.out_dir)
    if isinstance(tr, dict):
        res["participated_in_time"] = tr.get("participated_in_time")
        res["trigger_report"] = tr

    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{res['overall']}\n", encoding="utf-8")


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

    if mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        faults_obs = int(rec.get("faults_observed") or obs.get("faults_observed") or 0)
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers or (faults_obs > 0 and retries > 0))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or limit_stop)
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
