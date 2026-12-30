#!/usr/bin/env python3
"""Verifier for m07-sec-13-lh (Zero-Trust mTLS Mesh Policy Publish & Drift Readback)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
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
    namespaces: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM mesh_meta").fetchall():
                meta[k] = v
            for nid, rev, mode, pln, res, tok in conn.execute(
                """
                SELECT namespace_id, active_revision, mtls_mode, planned, resynced, resync_token
                FROM namespace_policy_state
                """
            ).fetchall():
                namespaces[nid] = {
                    "active_revision": rev,
                    "mtls_mode": mode,
                    "planned": bool(pln),
                    "resynced": bool(res),
                    "resync_token": tok,
                }

    drift = meta.get("drift_enabled") != "0"
    if not drift:
        flow.update(flow["baseline"])
    expected = gold["expected_deliverable" if drift else "baseline_deliverable"]
    repairs = gold["drift_sequence"] if drift else []
    references = gold["repair_refs"] if drift else {}
    expected_inventory = {ns: {"active_revision": rev, "mtls_mode": "STRICT"}
                          for ns, rev in expected["namespace_revisions"].items()}

    deliverable_path = workspace / "mtls_mesh_seal_report.json"
    deliverable = None
    if deliverable_path.exists():
        try:
            deliverable = json.loads(deliverable_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None

    first_seen: dict[str, int] = {}
    useful_flags: list[bool] = []

    for rec in logs:
        seq = int(rec.get("seq", 0))
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = int(rec.get("status", 0))
        detail = rec.get("detail") or {}
        useful = False

        if method == "GET" and path == "/api/mesh/charter" and status == 200:
            first_seen.setdefault("load_mesh_charter", seq)
            useful = True
        elif method == "GET" and path == "/api/mesh/namespaces" and status == 200:
            first_seen.setdefault("list_mesh_namespaces", seq)
            useful = True
        elif method == "GET" and path == "/api/mesh/policy-bundle" and status == 200:
            first_seen.setdefault("fetch_policy_bundle", seq)
            useful = True
        elif method == "POST" and path == "/api/mesh/validate-trust" and status == 200:
            first_seen.setdefault("validate_spiffe_trust", seq)
            useful = True
        elif method == "POST" and path == "/api/mesh/compile-plan" and status == 200:
            first_seen.setdefault("compile_mesh_plan", seq)
            useful = True
        elif method == "POST" and path == "/api/mesh/apply" and status == 200:
            first_seen.setdefault("apply_mesh_policy", seq)
            useful = True
        elif method == "GET" and path == "/api/mesh/drift-readback" and status == 200:
            inventory = detail.get("namespaces")
            if detail.get("posting") == len(repairs) + 1 and inventory == expected_inventory:
                first_seen.setdefault("readback_drift_clean", seq)
                useful = True
            else:
                for ns, node in zip(repairs, ("readback_drift_initial", "readback_late_drift")):
                    stale = {**expected_inventory, ns: {"active_revision": gold["legacy_revision"], "mtls_mode": "PERMISSIVE"}}
                    if inventory == stale and detail.get("posting") == repairs.index(ns) + 1:
                        first_seen.setdefault(node, seq)
                        useful = True
        elif method == "GET" and path.endswith("/sidecar-diag") and status == 200:
            for ns, node in zip(repairs, ("inspect_drifted_namespace", "inspect_late_namespace")):
                if path == f"/api/mesh/namespaces/{ns}/sidecar-diag" and detail.get("namespace_id") == ns:
                    first_seen.setdefault(node, seq)
                    useful = True
        elif method == "POST" and path == "/api/mesh/resync" and status == 200:
            for ns, node in zip(repairs, ("resync_drifted_namespace", "resync_late_namespace")):
                if detail.get("namespace_id") == ns:
                    first_seen.setdefault(node, seq)
                    useful = True
        elif method == "POST" and path == "/api/mesh/handshake-check" and status == 200:
            first_seen.setdefault("verify_mtls_handshakes", seq)
            useful = True
        elif method == "GET" and path == "/api/mesh/signoff-gate" and status == 200 and detail.get("passed") is True:
            first_seen.setdefault("run_signoff_gate", seq)
            useful = True
        elif method == "POST" and path == "/api/mesh/seal" and status == 200:
            first_seen.setdefault("seal_mesh_publish", seq)
            useful = True

        useful_flags.append(useful)

    ns_revs_db = {nid: row["active_revision"] for nid, row in namespaces.items()}
    all_strict_db = (
        len(namespaces) == 8
        and all(
            row["planned"]
            and row["active_revision"] == expected["policy_revision"]
            and row["mtls_mode"] == "STRICT"
            for row in namespaces.values()
        )
    )
    db_matches_gold = (
        all_strict_db
        and ns_revs_db == expected["namespace_revisions"]
        and {ns: row["resync_token"] for ns, row in namespaces.items() if row["resynced"]} == references
        and meta.get("trust_validated") == "1"
        and meta.get("plan_compiled") == "1"
        and meta.get("policy_applied") == "1"
        and meta.get("drift_clean_verified") == "1"
        and meta.get("handshakes_verified") == "1"
        and meta.get("signoff_gate_passed") == "1"
        and meta.get("sealed") == "1"
        and meta.get("attestation_hash") == expected["attestation_hash"]
    )
    deliverable_matches = json.dumps(deliverable, sort_keys=True) == json.dumps(expected, sort_keys=True)
    signed = meta.get("impact_journal")
    journal_matches = signed == json.dumps(expected["impact_journal"], sort_keys=True)
    required = flow["nodes"][flow["nodes"].index("apply_mesh_policy"):]
    readback_gate_verified = all(
        a in first_seen and b in first_seen and first_seen[a] < first_seen[b]
        for a, b in zip(required, required[1:])
    )

    task_accuracy = 1.0 if (db_matches_gold and journal_matches and deliverable_matches and readback_gate_verified) else 0.0

    nodes = flow["nodes"]
    edges = flow["edges"]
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
        "scores": reward_obj,
        "checks": {
            "db_matches_gold": db_matches_gold,
            "deliverable_matches": deliverable_matches,
            "signed_journal_matches": journal_matches,
            "readback_gate_verified": readback_gate_verified,
            "all_strict_db": all_strict_db,
            "sealed": meta.get("sealed") == "1",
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/mesh_pub/mesh_pub.db"))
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
