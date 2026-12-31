#!/usr/bin/env python3
"""Verifier for m06-sec-17-fyzev (SIEM Threat-Intel IOC Feed 2PC Ingestion Recovery)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

CLEAN_BUNDLES = {"IOC-104", "IOC-108"}
PRE_503_BUNDLES = {"IOC-102", "IOC-105"}
POST_504_BUNDLES = {"IOC-101", "IOC-105", "IOC-106"}
STALE_409_BUNDLES = {"IOC-101", "IOC-104", "IOC-108"}
ALL_ELIGIBLE = CLEAN_BUNDLES | PRE_503_BUNDLES | POST_504_BUNDLES
FAULT_ONLY_NODES = {"hit_503_fault", "retry_503_commit", "hit_504_fault", "reconcile_504_ingest"}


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
    events, corrupted = read_audit_log(log_dir / "ioc_2pc_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    staged_clean: set[str] = set()
    staged_503: set[str] = set()
    staged_504: set[str] = set()
    committed_clean: set[str] = set()
    seen_503: set[str] = set()
    retried_503: set[str] = set()
    seen_504: set[str] = set()
    pending_504: set[str] = set()
    committed_all: set[str] = set()
    duplicate_in_log = False
    ineligible_in_log = False
    blind_retry_504_in_log = False
    unreconciled_close_in_log = False
    seen_stale_bundles: set[str] = set()
    stale_refreshes = 0
    dirty = False
    final_reconciled = False
    baseline_mode = (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )
    baseline_504_committed: set[str] = set()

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

        if note == "BLIND_RETRY_AFTER_504":
            blind_retry_504_in_log = True
            duplicate_in_log = True
        elif note == "DUPLICATE_ATTEMPT" or (
            st == 409 and note not in ("INJECTED_409_STALE_LOCK", "STALE_ETAG_RETRY", "UNRECONCILED_CLOSE")
        ):
            duplicate_in_log = True
        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True
        if note == "UNRECONCILED_CLOSE":
            unreconciled_close_in_log = True

        useful = False
        if method == "GET" and path == "/api/ioc/bundles" and st == 200:
            if "fetch_ioc_bundles" not in done_seq:
                mark_start("fetch_ioc_bundles", seq)
                done_seq["fetch_ioc_bundles"] = seq
                useful = True
            elif stale_refreshes < len(seen_stale_bundles):
                stale_refreshes += 1
                useful = True
        elif method == "GET" and path == "/api/ioc/confidence-policy" and st == 200:
            if "read_confidence_policy" not in done_seq:
                mark_start("read_confidence_policy", seq)
                done_seq["read_confidence_policy"] = seq
                useful = True
        elif method == "GET" and path == "/api/ioc/siem-quota" and st == 200:
            if "check_siem_quota" not in done_seq:
                mark_start("check_siem_quota", seq)
                done_seq["check_siem_quota"] = seq
                useful = True
        elif method == "GET" and path == "/api/ioc/rule-syntax" and st == 200:
            if "validate_rule_syntax" not in done_seq:
                mark_start("validate_rule_syntax", seq)
                done_seq["validate_rule_syntax"] = seq
                useful = True
        elif method == "POST" and path == "/api/ioc/stage" and st == 200:
            bid = str(req.get("bundle_id", ""))
            if bid in CLEAN_BUNDLES and bid not in staged_clean:
                mark_start("stage_clean_bundles", seq)
                staged_clean.add(bid)
                useful = True
                if staged_clean == CLEAN_BUNDLES:
                    done_seq["stage_clean_bundles"] = seq
            if bid in PRE_503_BUNDLES and bid not in staged_503:
                mark_start("stage_503_bundle", seq)
                staged_503.add(bid)
                useful = True
                if staged_503 == PRE_503_BUNDLES:
                    done_seq["stage_503_bundle"] = seq
            if bid in POST_504_BUNDLES and bid not in staged_504:
                mark_start("stage_504_bundle", seq)
                staged_504.add(bid)
                useful = True
                if staged_504 == POST_504_BUNDLES:
                    done_seq["stage_504_bundle"] = seq
        elif method == "POST" and path == "/api/ioc/commit":
            bid = str(req.get("bundle_id", ""))
            if st == 409 and note == "INJECTED_409_STALE_LOCK" and bid in STALE_409_BUNDLES and bid not in seen_stale_bundles:
                seen_stale_bundles.add(bid)
                useful = True
            elif bid in CLEAN_BUNDLES and st == 200 and bid not in committed_clean:
                mark_start("commit_clean_bundles", seq)
                committed_clean.add(bid)
                committed_all.add(bid)
                if seen_503 or seen_504 or seen_stale_bundles:
                    dirty = True
                useful = True
                if committed_clean == CLEAN_BUNDLES:
                    done_seq["commit_clean_bundles"] = seq
            elif bid in PRE_503_BUNDLES and st == 503 and note == "INJECTED_503" and bid not in seen_503:
                mark_start("hit_503_fault", seq)
                seen_503.add(bid)
                useful = True
                if seen_503 == PRE_503_BUNDLES:
                    done_seq["hit_503_fault"] = seq
            elif bid in PRE_503_BUNDLES and st == 200 and bid not in retried_503:
                retried_503.add(bid)
                committed_all.add(bid)
                if seen_503 or seen_504 or seen_stale_bundles:
                    dirty = True
                useful = True
                if not baseline_mode and retried_503 == PRE_503_BUNDLES and seen_503 == PRE_503_BUNDLES:
                    mark_start("retry_503_commit", seq)
                    done_seq["retry_503_commit"] = seq
            elif bid in POST_504_BUNDLES and st == 504 and note == "INJECTED_504" and bid not in seen_504:
                mark_start("hit_504_fault", seq)
                seen_504.add(bid)
                pending_504.add(bid)
                committed_all.add(bid)
                dirty = True
                useful = True
                if bid in PRE_503_BUNDLES and bid in seen_503 and bid not in retried_503:
                    retried_503.add(bid)
                    if not baseline_mode and retried_503 == PRE_503_BUNDLES and seen_503 == PRE_503_BUNDLES:
                        mark_start("retry_503_commit", seq)
                        done_seq["retry_503_commit"] = seq
                if seen_504 == POST_504_BUNDLES:
                    done_seq["hit_504_fault"] = seq
            elif baseline_mode and bid in POST_504_BUNDLES and st == 200 and bid not in baseline_504_committed:
                baseline_504_committed.add(bid)
                committed_all.add(bid)
                useful = True
        elif method == "GET" and path == "/api/ioc/ingest-ledger" and st == 200:
            if pending_504:
                pending_504.clear()
                useful = True
            if committed_all == ALL_ELIGIBLE and (dirty or baseline_mode) and not final_reconciled:
                dirty = False
                final_reconciled = True
                useful = True
                if not baseline_mode and seen_504 == POST_504_BUNDLES:
                    mark_start("reconcile_504_ingest", seq)
                    done_seq["reconcile_504_ingest"] = seq
        elif method == "POST" and path == "/api/ioc/activate-ruleset" and st == 200:
            if "activate_siem_ruleset" not in done_seq:
                mark_start("activate_siem_ruleset", seq)
                done_seq["activate_siem_ruleset"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_ing: dict[str, tuple[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM siem_meta").fetchall():
                db_meta[k] = v
            for bid, iid, cnt in c.execute("SELECT bundle_id, ingestion_id, indicator_count FROM committed_ingestions").fetchall():
                db_ing[bid] = (iid, int(cnt))

    dup_violation = duplicate_in_log or db_meta.get("duplicate_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"
    blind_retry_504 = blind_retry_504_in_log or db_meta.get("blind_retry_after_504") == "1"
    unreconciled_close = unreconciled_close_in_log or db_meta.get("unreconciled_close") == "1"

    db_ok = (
        db_meta.get("activated") == "1"
        and db_meta.get("ruleset_checkpoint") == gold["ruleset_checkpoint"]
        and sorted(db_ing.keys()) == gold["ingested_bundles"]
        and all(db_ing[k][0] == v for k, v in gold["ingestion_ids"].items())
        and sum(v[1] for v in db_ing.values()) == int(gold["total_indicators_active"])
    )

    deliv_path = workspace / "siem_ioc_ingestion_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    active_nodes = [n for n in flow["nodes"] if not (baseline_mode and n in FAULT_ONLY_NODES)]
    active_node_set = set(active_nodes)
    active_edges = [
        [u, v] for u, v in flow["edges"] if u in active_node_set and v in active_node_set
    ]
    missing_nodes = [n for n in active_nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in active_edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    faults_ok = (
        True
        if baseline_mode
        else (
            seen_503 == PRE_503_BUNDLES
            and retried_503 == PRE_503_BUNDLES
            and seen_504 == POST_504_BUNDLES
            and seen_stale_bundles == STALE_409_BUNDLES
            and final_reconciled
        )
    )
    ta = 1.0 if (db_ok and deliv_ok and not dup_violation and not inelig_violation and not blind_retry_504 and not unreconciled_close and not missing_nodes and faults_ok) else 0.0
    comp = round((len(active_nodes) - len(missing_nodes)) / len(active_nodes), 6)
    order = round((len(active_edges) - len(failed_edges)) / len(active_edges), 6)
    focus = round(sum(1 for x in useful_flags if x) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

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
        "blind_retry_after_504": blind_retry_504,
        "unreconciled_close": unreconciled_close,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/ioc_2pc/ioc_ingest.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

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
