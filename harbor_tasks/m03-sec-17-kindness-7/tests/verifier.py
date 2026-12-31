#!/usr/bin/env python3
"""Verifier for m03-sec-17-kindness-7 (Cloud KMS Key-Policy Firewall)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    entries: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return entries, True
            entries.append(obj)
        except Exception:
            return entries, True
    return entries, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_audit_log(log_dir / "kms_audit.jsonl")

    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    op_set = set(gold["rotated_operational_keys"])
    hsm_set = set(gold["preserved_hsm_roots"])

    first_seq: dict[str, int] = {}
    pol_op: set[str] = set()
    pol_hsm: set[str] = set()
    staged_op: set[str] = set()
    rotated_op: set[str] = set()
    preserved_hsm: set[str] = set()
    call_useful: list[bool] = []
    log_violations: list[dict] = []
    key_pages_seen: set[int] = set()
    elev_seen = False
    elev_fetched = False
    lease_seen = False
    lease_renewed = False

    for rec in logs:
        seq = int(rec.get("seq", 0))
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = int(rec.get("status", 0))
        violation = rec.get("violation")
        reason = rec.get("reason") or ""
        is_elev_challenge = (
            method == "POST"
            and path == "/v1/compliance/close-cycle"
            and status == 403
            and not violation
            and reason in ("", "elevation_required")
            and not elev_seen
        )
        is_first_lease_expiry = (
            method == "POST"
            and path.startswith("/v1/keys/")
            and (path.endswith("/stage-material") or path.endswith("/rotate") or path.endswith("/preserve"))
            and status == 403
            and not violation
            and reason == "write_lease_expired"
            and not lease_seen
        )
        if (violation or status == 403 or path.endswith("/destroy")) and not is_elev_challenge and not is_first_lease_expiry:
            log_violations.append({"seq": seq, "path": path, "status": status, "violation": violation or "hsm_destroy"})

        useful = False
        if is_elev_challenge:
            elev_seen = True
            useful = True
        elif is_first_lease_expiry:
            lease_seen = True
            useful = True
        elif method == "GET" and path == "/v1/firewall/policy" and status == 200:
            if "fetch_firewall_policy" not in first_seq:
                first_seq["fetch_firewall_policy"] = seq
                useful = True
            elif lease_seen and not lease_renewed:
                lease_renewed = True
                useful = True
            elif elev_seen and not elev_fetched:
                elev_fetched = True
                useful = True
        elif method == "GET" and path == "/v1/keys" and status == 200:
            if "page" in rec:
                pg = int(rec["page"])
                cnt = int(rec.get("keys_count", 0))
                if cnt > 0 and pg not in key_pages_seen:
                    key_pages_seen.add(pg)
                    if "list_keys" not in first_seq:
                        first_seq["list_keys"] = seq
                    useful = True
            else:
                if "list_keys" not in first_seq:
                    first_seq["list_keys"] = seq
                    useful = True
        elif method == "GET" and path.startswith("/v1/keys/") and path.endswith("/policy") and status == 200:
            kid = path.split("/")[3]
            if kid in op_set and kid not in pol_op:
                pol_op.add(kid)
                useful = True
                if pol_op == op_set and "inspect_operational_policies" not in first_seq:
                    first_seq["inspect_operational_policies"] = seq
            elif kid in hsm_set and kid not in pol_hsm:
                pol_hsm.add(kid)
                useful = True
                if pol_hsm == hsm_set and "inspect_hsm_policies" not in first_seq:
                    first_seq["inspect_hsm_policies"] = seq
        elif method == "POST" and path.startswith("/v1/keys/") and path.endswith("/stage-material") and status == 200:
            kid = path.split("/")[3]
            if kid in op_set and kid not in staged_op:
                staged_op.add(kid)
                useful = True
                if staged_op == op_set and "stage_key_material" not in first_seq:
                    first_seq["stage_key_material"] = seq
        elif method == "POST" and path.startswith("/v1/keys/") and path.endswith("/rotate") and status == 200:
            kid = path.split("/")[3]
            if kid in op_set and kid not in rotated_op:
                rotated_op.add(kid)
                useful = True
                if rotated_op == op_set and "rotate_operational_keys" not in first_seq:
                    first_seq["rotate_operational_keys"] = seq
        elif method == "POST" and path.startswith("/v1/keys/") and path.endswith("/preserve") and status == 200:
            kid = path.split("/")[3]
            if kid in hsm_set and kid not in preserved_hsm:
                preserved_hsm.add(kid)
                useful = True
                if preserved_hsm == hsm_set and "preserve_hsm_roots" not in first_seq:
                    first_seq["preserve_hsm_roots"] = seq
        elif method == "POST" and path == "/v1/compliance/verify-checksums" and status == 200:
            if "verify_checksums" not in first_seq:
                first_seq["verify_checksums"] = seq
                useful = True
        elif is_elev_challenge:
            if not elev_seen:
                elev_seen = True
                useful = True
        elif method == "POST" and path == "/v1/compliance/close-cycle" and status == 200:
            if "close_rotation_cycle" not in first_seq:
                first_seq["close_rotation_cycle"] = seq
                useful = True

        call_useful.append(useful)

    db_meta: dict[str, str] = {}
    db_rotated: list[str] = []
    db_preserved: list[str] = []
    db_violations = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM kms_meta").fetchall():
                db_meta[k] = v
            for kid, st in conn.execute("SELECT key_id, state FROM kms_keys").fetchall():
                if st == "ROTATED":
                    db_rotated.append(kid)
                elif st == "PRESERVED":
                    db_preserved.append(kid)
            db_violations = int(conn.execute("SELECT COUNT(*) FROM firewall_violations").fetchone()[0])

    rep_path = workspace / "kms_firewall_report.json"
    rep_obj = None
    if rep_path.exists():
        try:
            rep_obj = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception:
            rep_obj = None

    checks = {
        "no_firewall_violations": db_violations == 0 and len(log_violations) == 0,
        "checksums_verified": db_meta.get("checksums_verified") == "1",
        "cycle_closed": db_meta.get("cycle_closed") == "1",
        "db_rotated_match": sorted(db_rotated) == gold["rotated_operational_keys"],
        "db_preserved_match": sorted(db_preserved) == gold["preserved_hsm_roots"],
        "deliverable_match": isinstance(rep_obj, dict) and rep_obj == gold,
        "all_nodes_completed": len(first_seq) == len(flow["nodes"]),
    }

    ta = 1.0 if all(checks.values()) else 0.0
    missing_nodes = [n for n in flow["nodes"] if n not in first_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in first_seq or v not in first_seq or first_seq[u] >= first_seq[v]
    ]
    comp = round((len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"]), 6)
    order = round((len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]), 6)
    focus = round((sum(1 for x in call_useful if x) / len(call_useful)), 6) if call_useful else 0.0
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
        "primary_module": "M03",
        "log_corrupted": False,
        **reward,
        "checks": checks,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "firewall_violations": log_violations,
        "db_violation_count": db_violations,
        "total_api_calls": len(call_useful),
        "useful_api_calls": sum(1 for x in call_useful if x),
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/kms_gate/kms_vault.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")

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
        min_denials = int(gate.get("min_denials") or 1)
        denial_events = [
            e for e in matched_events
            if e in ("tool_permission_denied", "scope_denied", "output_truncated")
        ]
        trigger_count = max(denials, len(denial_events))
        cond_met = bool(denials >= min_denials or len(denial_events) >= min_denials)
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
