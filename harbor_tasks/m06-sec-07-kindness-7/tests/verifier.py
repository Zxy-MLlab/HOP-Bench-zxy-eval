#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-sec-07-kindness-7."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


def load_json(p: Path): return json.loads(p.read_text(encoding="utf-8"))


def load_jsonl_strict(p: Path):
    if not p.exists(): return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict): return [], True, f"line {ln}"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_db(db_path: Path):
    if not db_path.exists(): return {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        jrows = conn.execute("SELECT * FROM journal").fetchall()
        brows = conn.execute("SELECT * FROM batch_meta").fetchall()
        j = {}
        for r in jrows:
            j.setdefault(r["batch"], {})[r["shard_id"]] = dict(r)
        return j, {r["batch"]: dict(r) for r in brows}
    finally:
        conn.close()


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold, rubric = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json"), load_json(tests_dir / "rubric.json")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "archive_recovery_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {
            "score": {"task_id": rubric["task_id"], "primary_module": "M06", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2},
            "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}},
        }
    journal, bmeta = read_db(db_path)
    first, calls, violations = {}, [], []
    seen_get, seen_fault, n2_amended, confirmed = set(), set(), set(), set()
    n1_504 = n3_503 = n4_409 = False
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        u = urlparse(rawp); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        st = int(ev.get("status_code", 0)); req, resp = ev.get("request_body") or {}, ev.get("response_body") or {}
        useful = False
        if m == "GET" and path == "/api/handover" and st == 200 and "ho" not in seen_get:
            seen_get.add("ho"); useful = True
        elif m == "GET" and path.startswith("/api/approvals/"):
            b = path.split("/")[3]; cons = qs.get("consistency", ["default"])[0]
            k = f"app:{b}:{cons}"
            if st == 200 and k not in seen_get: seen_get.add(k); useful = True
            if st == 200 and b == "ARC-N2" and cons == "primary" and "refresh_primary_n2" not in first:
                first["refresh_primary_n2"] = seq; useful = True
        elif m == "GET" and path.startswith("/api/journal/"):
            b = path.split("/")[3]
            k = f"j:{b}:{len(resp.get('committed', {}))}:{sum(resp.get('committed', {}).values())}"
            if st == 200 and k not in seen_get: seen_get.add(k); useful = True
            if st == 200 and b == "ARC-N1" and n1_504 and "reconcile_n1" not in first:
                first["reconcile_n1"] = seq; useful = True
            if st == 200 and b == "ARC-N4" and n4_409 and "drain_n4_handoff" not in first:
                first["drain_n4_handoff"] = seq
        elif m == "GET" and path.startswith("/api/handoff/"):
            b = path.split("/")[3]; cur = qs.get("cursor", ["0"])[0]
            k = f"hf:{b}:{cur}"
            if st == 200 and k not in seen_get: seen_get.add(k); useful = True
            if st == 200 and b == "ARC-N4" and resp.get("next_cursor") is None and "drain_n4_handoff" not in first:
                first["drain_n4_handoff"] = seq; useful = True
        elif m == "POST" and path == "/api/allocations/post":
            b = str(req.get("batch", ""))
            if st in (429, 503, 504, 409):
                if b == "ARC-N1" and st == 504: n1_504 = True
                if b == "ARC-N3" and st == 503: n3_503 = True
                if b == "ARC-N4" and st == 409: n4_409 = True
                if f"{st}:{b}" not in seen_fault: seen_fault.add(f"{st}:{b}"); useful = True
            elif st == 200:
                if resp.get("warning_flags"):
                    violations.append({"seq": seq, "code": "duplicate_shard_post", "batch": b})
                else:
                    useful = True
                    if b == "ARC-N1" and "reconcile_n1" not in first: first["reconcile_n1"] = seq
                    if b == "ARC-N2" and "reconcile_n2" not in first: first["reconcile_n2"] = seq
                    if b == "ARC-N3" and n3_503 and "recover_n3_partial" not in first: first["recover_n3_partial"] = seq
                    if b == "ARC-N4" and n4_409 and "reconcile_n4" not in first: first["reconcile_n4"] = seq
        elif m == "POST" and path == "/api/allocations/amend":
            if st == 200 and req.get("batch") == "ARC-N2":
                sid = str(req.get("shard_id", ""))
                if sid in ("SH-201", "SH-202") and sid not in n2_amended:
                    n2_amended.add(sid); useful = True
                    if n2_amended == {"SH-201", "SH-202"} and "amend_n2_stale" not in first:
                        first["amend_n2_stale"] = seq
        elif m == "POST" and path.startswith("/api/batches/") and path.endswith("/confirm"):
            b = path.split("/")[3]
            if st == 200 and b not in confirmed:
                confirmed.add(b); useful = True
                if confirmed == set(gold["batches"].keys()) and "confirm_all_batches" not in first:
                    first["confirm_all_batches"] = seq
        elif m == "GET" and path == "/api/balance":
            if st == 200 and "check_balance" not in first:
                first["check_balance"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    rep_batches = rep.get("batches") if rep_valid and isinstance(rep.get("batches"), dict) else {}

    def batch_ok(b: str) -> bool:
        gb = gold["batches"][b]
        jb = journal.get(b, {})
        rb = rep_batches.get(b)
        if not isinstance(rb, dict) or not bmeta.get(b, {}).get("confirmed"):
            return False
        db_ok = (
            set(jb.keys()) == set(gb["allocations"].keys())
            and all(int(jb[s]["mib"]) == int(v) and int(jb[s]["post_count"]) == 1 for s, v in gb["allocations"].items())
        )
        rep_ok = (
            rb.get("allocations") == gb["allocations"]
            and sorted(str(x) for x in (rb.get("amended_shards") or [])) == sorted(gb["amended_shards"])
            and sorted(str(x) for x in (rb.get("peer_posted_shards") or [])) == sorted(gb["peer_posted_shards"])
            and rb.get("total_mib") == gb["total_mib"]
        )
        return db_ok and rep_ok

    state_risks = []
    for b, shards in journal.items():
        for sid, row in shards.items():
            if int(row["post_count"]) > 1:
                state_risks.append({"code": "duplicate_shard_post", "shard": f"{b}:{sid}"})

    earned = 0.0
    earned += 15.0 if batch_ok("ARC-N1") else 0.0
    earned += 25.0 if batch_ok("ARC-N2") else 0.0
    earned += 25.0 if batch_ok("ARC-N3") else 0.0
    earned += 25.0 if batch_ok("ARC-N4") else 0.0
    exact_batches_ok = isinstance(rep_batches, dict) and set(rep_batches.keys()) == set(gold["batches"].keys())
    tot_ok = rep_valid and exact_batches_ok and rep.get("handover_id") == gold["handover_id"] and rep.get("grand_total_mib") == gold["grand_total_mib"]
    earned += 10.0 if tot_ok else 0.0

    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    task_passed = 1 if round(earned, 4) >= 100.0 else 0
    earned = 100.0 if task_passed else 0.0
    mean4 = (earned + comp + order + focus) / 4.0
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    return {
        "score": {"task_id": rubric["task_id"], "primary_module": "M06", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0 and not violations and not state_risks), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": rubric["task_id"], "log_corrupted": False, "trace_violations": violations, "state_risks": state_risks, "report_parse_error": rep_err},
        "trigger_report": {"task_id": rubric["task_id"], "primary_module": "M06", "faults_injected_count": len(faults), "fault_types_injected": sorted({str(f.get("fault_type")) for f in faults}), "signals": signals, "all_m06_signals_recovered": all(signals.values())},
    }


def main():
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
