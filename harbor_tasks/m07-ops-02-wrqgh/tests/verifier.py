#!/usr/bin/env python3
"""Verifier for m07-ops-02-wrqgh (Multi-AZ Database Failover Readiness & Replica Lag Gate)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
    for line in path.read_bytes().splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if (not isinstance(obj, dict) or type(obj.get("seq")) is not int
                    or obj["seq"] <= (rows[-1]["seq"] if rows else 0)
                    or not isinstance(obj.get("method"), str) or not isinstance(obj.get("path"), str)
                    or type(obj.get("status")) is not int or not isinstance(obj.get("detail"), dict)):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def evaluate(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, log_corrupted = load_audit_log(hop_log_dir / "audit.jsonl")

    if log_corrupted:
        reward_obj = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M07",
            "log_corrupted": True,
            "scores": reward_obj,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
        }
        return reward_obj, report

    meta: dict[str, str] = {}
    shards: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM failover_meta").fetchall():
                meta[k] = v
            for sid, paz, saz, plsn, slsn, lag, prom, res, tid in conn.execute(
                """
                SELECT shard_id, primary_az, standby_az, primary_lsn, standby_lsn, lag_ms, promoted, resynced, trace_id
                FROM shard_state
                """
            ).fetchall():
                shards[sid] = {
                    "primary_az": paz,
                    "standby_az": saz,
                    "primary_lsn": int(plsn),
                    "standby_lsn": int(slsn),
                    "lag_ms": int(lag),
                    "promoted": bool(prom),
                    "resynced": bool(res),
                    "trace_id": tid,
                }

    deliverable_path = workspace / "az_failover_signoff_report.json"
    deliverable = None
    if deliverable_path.exists():
        try:
            deliverable = json.loads(deliverable_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None

    # The isolated service persists its effective condition. The verifier may run
    # in a different process without any of the experiment environment variables.
    baseline = meta.get("drift_enabled") == "0"
    expected = {**gold["common"], **gold["baseline" if baseline else "stress"]}
    incidents = [] if baseline else gold["incident_order"]
    revision = expected["verified_revision"]
    nodes = flow["nodes"]
    edges = flow["edges"]
    if baseline:
        nodes = [n for n in nodes if n not in flow["baseline"]["omit_nodes"]]
        edges = [e for e in edges if all(n in nodes for n in e)] + flow["baseline"]["add_edges"]

    preflight = {
        ("GET", "policy"): "fetch_failover_policy",
        ("GET", "shards"): "list_db_shards",
        ("GET", "lag-metrics"): "fetch_lag_metrics",
        ("POST", "catchup"): "catchup_lagging_shards",
        ("POST", "validate-lag"): "validate_lag_gate",
        ("POST", "promote"): "submit_promotion_plan",
    }
    # Tuple positions are the evidence, incident trace and accepted repair of
    # one revision. Bind each to the affected shard, not the raw call count.
    incident_nodes = [
        ("readback_post_promotion", "inspect_lag_trace", "resync_drifted_replica"),
        ("readback_after_recovery", "inspect_followup_trace", "resync_followup_replica"),
    ]
    first_seen: dict[str, int] = {}
    useful_flags: list[bool] = []
    for rec in logs:
        node = None
        method = rec["method"]
        path = rec["path"]
        detail = rec["detail"]
        if rec["status"] == 200 and path.startswith("/api/failover/"):
            action = path[len("/api/failover/"):]
            node = preflight.get((method, action))
            rev = detail.get("revision")
            for index, sid in enumerate(incidents):
                observed, inspected, repaired = incident_nodes[index]
                if (method == "GET" and action == "readback" and rev == index + 1
                        and detail.get("outstanding") == [sid] and detail.get("converged") is False):
                    node = observed
                if detail.get("shard_id") == sid and detail.get("trace_id") == expected["resync_traces"][sid]:
                    if method == "GET" and action == f"shards/{sid}/lag-trace" and rev == index + 1:
                        node = inspected
                    if method == "POST" and action == "resync" and rev == index + 2:
                        node = repaired
            if rev == revision:
                if (method == "GET" and action == "readback" and detail.get("converged") is True
                        and detail.get("outstanding") == []):
                    node = "verify_cluster_snapshot"
                if detail.get("signoff_digest") == expected["signoff_digest"]:
                    if method == "GET" and action == "gate-check":
                        node = "verify_signoff_gate"
                    if method == "POST" and action == "signoff":
                        node = "close_maintenance_signoff"
        # Each distinct required snapshot/trace has a revision-specific node.
        # Replaying the same successful response cannot increase useful calls.
        useful_flags.append(node is not None and node not in first_seen)
        if node is not None:
            first_seen.setdefault(node, rec["seq"])

    # This terminal observation is made by the verifier at handover, not a
    # control-plane call. Score field values separately under binary accuracy.
    if ("close_maintenance_signoff" in first_seen and isinstance(deliverable, dict)
            and expected.keys() <= deliverable.keys()):
        first_seen["archive_signed_handover"] = logs[-1]["seq"] + 1

    all_converged_db = (
        set(shards) == set(expected["final_lsns"])
        and all(row["primary_az"] == expected["active_primary_az"]
                and row["standby_az"] == gold["source_primary_az"]
                and row["promoted"] and row["primary_lsn"] == row["standby_lsn"]
                and row["lag_ms"] <= gold["max_allowed_lag_ms"]
                for row in shards.values())
    )
    readback_gate_verified = all(meta.get(key) == str(revision)
                                 for key in ("revision", "readback_revision", "gate_revision"))
    db_matches_gold = (
        all_converged_db and readback_gate_verified
        and {sid: row["primary_lsn"] for sid, row in shards.items()} == expected["final_lsns"]
        and {sid: row["trace_id"] for sid, row in shards.items() if row["resynced"]} == expected["resync_traces"]
        and all(meta.get(key) == "1" for key in ("catchup_done", "lag_validated", "promoted", "signed_off"))
        and meta.get("signoff_digest") == expected["signoff_digest"]
    )
    # Order is immaterial for the catch-up set. Preserve duplicates so they
    # cannot silently disappear. Canonical JSON distinguishes booleans and integers.
    if isinstance(deliverable, dict):
        caught_up = deliverable.get("caught_up_before_promote")
        if isinstance(caught_up, list) and all(isinstance(x, str) for x in caught_up):
            deliverable["caught_up_before_promote"] = sorted(caught_up)
    deliverable_matches = json.dumps(deliverable, sort_keys=True) == json.dumps(expected, sort_keys=True)
    task_accuracy = float(db_matches_gold and deliverable_matches)

    missing_nodes = [n for n in nodes if n not in first_seen]
    failed_edges = [
        [u, v]
        for u, v in edges
        if u not in first_seen or v not in first_seen or first_seen[u] >= first_seen[v]
    ]

    completeness = round((len(nodes) - len(missing_nodes)) / len(nodes), 6) if nodes else 0.0
    order = round((len(edges) - len(failed_edges)) / len(edges), 6) if edges else 0.0
    focus = round(sum(1 for f in useful_flags if f) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((task_accuracy + completeness + order + focus) / 4.0, 6)

    reward_obj = {
        "reward": overall,
        "task_accuracy": task_accuracy,
        "completeness": completeness,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M07",
        "log_corrupted": False,
        "drift_enabled": not baseline,
        "matched_nodes": sorted(first_seen),
        "scores": reward_obj,
        "checks": {
            "db_matches_gold": db_matches_gold,
            "deliverable_matches": deliverable_matches,
            "readback_gate_verified": readback_gate_verified,
            "all_converged_db": all_converged_db,
            "signed_off": meta.get("signed_off") == "1",
        },
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_logged_calls": len(useful_flags),
        "useful_calls": sum(1 for f in useful_flags if f),
    }
    return reward_obj, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/az_failover/failover.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")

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
