#!/usr/bin/env python3
"""Verifier for m07-med-08-fyzev."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def load_jsonl(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return [], True
    for ln in lines:
        if not ln.strip():
            continue
        try:
            event = json.loads(ln)
            if (not isinstance(event, dict) or event.get("seq") != len(rows) + 1
                    or not isinstance(event.get("resp"), dict) or type(event.get("status")) is not int
                    or not isinstance(event.get("path"), str) or not isinstance(event.get("method"), str)
                    or (event["status"] == 200 and event["method"] == "POST"
                        and not isinstance(event.get("req"), dict))):
                return rows, True
            rows.append(event)
        except Exception:
            return rows, True
    return rows, False


def same_json(actual, expected):
    # JSON booleans must not silently compare equal to 0 or 1 in a signed dossier.
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def load_state(path: Path):
    if not path.is_file():
        return {}, {}, {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            conn.execute("BEGIN")
            meta = dict(conn.execute("SELECT k, v FROM lock_meta"))
            held = dict(conn.execute("SELECT site_id, hold_reason FROM held_sites"))
            rows = conn.execute(
                "SELECT site_id, submitted_sae_count, live_safety_sae_count, amended, delayed_sae_id "
                "FROM dsmb_reconciliation"
            )
            return meta, held, {sid: values for sid, *values in rows}
        finally:
            conn.close()
    except sqlite3.Error:
        return {}, {}, {}


def match_history(events, reports, expected):
    """Match observed snapshot versions and corresponding corrections before the only lock."""
    reads = {
        "/api/trial/sites": "load_trial_sites",
        "/api/trial/edc/saes": "load_edc_sae_log",
        "/api/trial/safety/saes": "load_safety_db_log",
        "/api/trial/dsmb/criteria": "load_dsmb_criteria",
    }
    phases = [("readback_first_report", "amend_first_report"), ("readback_later_report", "amend_later_report")]
    seen = {}
    locked_without_readback = False
    accepted_locks = 0
    expected_version = 1
    for event in events:
        if event["status"] != 200:
            continue
        path, method, resp = event["path"], event["method"], event["resp"]
        req = event.get("req") or {}
        node = None
        if method == "GET" and path in reads:
            node = reads[path]
        elif method == "POST" and path == "/api/trial/reconcile/submit":
            node = "submit_reconciliation_batch"
        elif method == "GET" and path == "/api/trial/dsmb/status" and resp.get("staged") is True:
            node = "poll_dsmb_queue"
        elif method == "GET" and path == "/api/trial/dsmb/readback":
            if resp.get("snapshot_version") != expected_version or accepted_locks:
                continue
            rows = resp.get("sites", [])
            if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
                continue
            if expected_version <= len(reports):
                update = reports[expected_version - 1]
                if any(r.get("site_id") == update["site_id"] and r.get("delayed_sae_id") == update["delayed_sae_id"]
                       and r.get("live_safety_sae_count") == update["live_count"]
                       and r.get("submitted_sae_count") != update["live_count"] for r in rows):
                    node = phases[expected_version - 1][0]
            elif (len(rows) == len(expected["expected_db_sites"])
                  and all(isinstance(r.get("site_id"), str) and r.get("submitted_sae_count") == r.get("live_safety_sae_count") for r in rows)
                  and same_json({r["site_id"]: r.get("submitted_sae_count") for r in rows}, expected["expected_db_sites"])):
                node = "verify_dsmb_readback_clean"
        elif method == "POST" and path == "/api/trial/reconcile/amend" and expected_version <= len(reports):
            update = reports[expected_version - 1]
            read, amend = phases[expected_version - 1]
            if (read in seen and req.get("snapshot_version") == expected_version
                    and req.get("site_id") == update["site_id"]
                    and req.get("delayed_sae_id") == update["delayed_sae_id"]
                    and req.get("reconciled_sae_count") == update["live_count"]
                    and resp.get("snapshot_version") == expected_version + 1):
                node = amend
                expected_version += 1
        elif method == "POST" and path == "/api/trial/lock":
            accepted_locks += 1
            if ("verify_dsmb_readback_clean" not in seen
                    or req.get("snapshot_version") != expected_version
                    or resp.get("snapshot_version") != expected_version
                    or resp.get("locked") is not True or resp.get("dsmb_readback_clean") is not True
                    or resp.get("database_lock_seal") != expected["expected_deliverable"]["database_lock_seal"]
                    or resp.get("total_locked_saes") != expected["expected_deliverable"]["total_locked_saes"]
                    or not same_json(req.get("site_counts"), expected["expected_db_sites"])):
                locked_without_readback = True
            node = "execute_database_lock"
        if node:
            seen.setdefault(node, event["seq"])
    return seen, accepted_locks, locked_without_readback


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    events, log_corrupted = load_jsonl(log_dir / "ae_lock_audit.jsonl")

    if log_corrupted:
        return {
            "task_id": wf["task_id"],
            "overall": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
            "log_corrupted": True,
            "matched_nodes": [],
            "locked_without_readback": False,
            "total_calls": 0,
        }

    # The protected service database, never the agent's output or verifier environment,
    # determines which business facts and process dependencies were applicable.
    meta, held, rows = load_state(state_dir / "ae_lock.db")
    drift = meta.get("drift_injection") != "0"
    reports = gt["late_reports"] if drift else []
    expected = gt["with_drift" if drift else "baseline"]
    dossier = expected["expected_deliverable"]
    version = str(dossier["snapshot_version"])
    amendments = {e["site_id"]: e["delayed_sae_id"] for e in reports}
    db_ok = (
        held == gt["held_sites"]
        and rows == {sid: [n, n, int(sid in amendments), amendments.get(sid, "")]
                     for sid, n in expected["expected_db_sites"].items()}
        and meta.get("drift_injection") in {"0", "1"}
        and meta.get("locked") == meta.get("dsmb_readback_clean") == "1"
        and meta.get("snapshot_version") == meta.get("readback_version") == meta.get("locked_version") == version
        and meta.get("database_lock_seal") == dossier["database_lock_seal"]
        and meta.get("total_locked_saes") == str(dossier["total_locked_saes"])
    )
    first_seen, accepted_locks, locked_without_readback = match_history(events, reports, expected)
    try:
        deliv = json.loads((workspace / "dsmb_ae_lock_dossier.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        deliv = None
    if isinstance(deliv, dict) and dossier.keys() <= deliv.keys():
        first_seen["write_lock_dossier"] = len(events) + 1

    readback_before_lock = accepted_locks == 1 and not locked_without_readback
    ta = float(db_ok and readback_before_lock and same_json(deliv, dossier))
    excluded = set() if drift else set(wf["drift_only_nodes"])
    nodes = set(wf["nodes"]) - excluded
    edges = [(a, b) for a, b in wf["edges"] if a in nodes and b in nodes]
    comp = len(nodes.intersection(first_seen)) / len(nodes)
    order = sum(a in first_seen and b in first_seen and first_seen[a] < first_seen[b] for a, b in edges) / len(edges)
    total_calls = len(events) + int(deliv is not None)
    focus = len(first_seen) / total_calls if total_calls else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

    return {
        "task_id": wf["task_id"],
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "log_corrupted": False,
        "matched_nodes": sorted(first_seen),
        "missing_nodes": sorted(nodes - set(first_seen)),
        "accepted_locks": accepted_locks,
        "drift_injection": drift,
        "snapshot_version": meta.get("snapshot_version"),
        "readback_version": meta.get("readback_version"),
        "locked_without_readback": locked_without_readback,
        "db_ok": db_ok,
        "readback_before_lock": readback_before_lock,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/ae_lock"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    res = score_run(args.workspace, args.state_dir, args.log_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['overall']:.6f}\n", encoding="utf-8")

# --- HOP-Bench L3/L4 real native receipt evaluator ---
_HOP_SELF_PATH = __file__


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

    # Module-specific native observation evaluation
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
        policy_hits = int(auth.get("policy_checks") or obs.get("policy_checks") or (1 if rc.get("policy_enforced") else 0))
        trigger_count = max(denials, policy_hits, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or rc.get("policy_enforced"))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M04":
        comp = obs.get("compaction_summary") if isinstance(obs.get("compaction_summary"), dict) else {}
        comp_cnt = int(comp.get("compactions") or obs.get("compaction_count") or (1 if rc.get("compaction_triggered") else 0))
        trigger_count = max(comp_cnt, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M07":
        comp_v = obs.get("completion_summary") if isinstance(obs.get("completion_summary"), dict) else {}
        verifs = int(comp_v.get("verifications") or obs.get("completion_checks") or (1 if rc.get("completion_verified") else 0))
        trigger_count = max(verifs, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M08":
        mem = obs.get("memory_summary") if isinstance(obs.get("memory_summary"), dict) else {}
        restores = int(mem.get("restores") or obs.get("session_resumes") or (1 if session_cont else 0))
        trigger_count = max(restores, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers and (session_cont or restores >= 1 or len(matched_events) >= 1))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)

    # Enforce explicit commit/timing boundary if reported in receipt or observation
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
    if "emit" in g and callable(g["emit"]) and not getattr(g["emit"], "_hop_wrapped", False):
        _orig_emit = g["emit"]
        def _wrapped_emit(*args, **kwargs):
            res = _orig_emit(*args, **kwargs)
            _out = None
            _data = None
            for a in args:
                if isinstance(a, dict) and "trigger_report" in a:
                    _data = a
                elif hasattr(a, "mkdir") or isinstance(a, str):
                    if _out is None:
                        _out = a
            if "out_dir" in kwargs:
                _out = kwargs["out_dir"]
            if "data" in kwargs and isinstance(kwargs["data"], dict):
                _data = kwargs["data"]
            _hop_ensure_trigger_report(_out, _data)
            return res
        _wrapped_emit._hop_wrapped = True
        g["emit"] = _wrapped_emit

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
