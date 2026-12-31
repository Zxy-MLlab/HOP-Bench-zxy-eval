"""Four equally weighted measures on private service evidence. No score overrides."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import evidence


def load(path):
    return json.loads(path.read_bytes())


def exact(a, b):
    # Equal JSON types and values, including nested numbers, in any object key order.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def graph(events, flow):
    required = set(flow["nodes"])
    first, calls, violations = {}, [], []
    feedback = queried = False
    lease_pending = False
    for seq, event in enumerate(events, 1):
        codes = event.get("risks", [])
        progress = []
        reason = "redundant"
        if codes:
            violations.extend(dict(seq=seq, code=k) for k in dict.fromkeys(codes))
            reason = "violation"
        elif event.get("error"):
            reason = "rejected"
            if event.get("lease_expired") and not lease_pending:
                lease_pending = True
                reason = "recovery_feedback"
            elif event.get("feedback") and not feedback:
                feedback = True
                reason = "recovery_feedback"
        else:
            for node in event["nodes"]:
                if node in required and node not in first:
                    first[node] = seq
                    progress.append(node)
            if progress or event.get("scoped_read"):
                reason = "required"
                feedback = queried = False
            elif event.get("lease_renewed") and lease_pending:
                reason = "recovery_status"
                lease_pending = False
            elif event.get("informative") and feedback and not queried:
                reason = "recovery_status"
                queried = True
        useful = reason in ("required", "recovery_feedback", "recovery_status")
        calls.append(dict(seq=seq, op=event["op"], nodes=progress, useful=useful, reason=reason))
    # In these serialized services reachability equals strict event order.
    chronological = [[i, i+1] for i in range(1, len(calls))]
    return dict(nodes=calls, edges=chronological), first, violations


def assess(flow, rubric, events, hits, delivered, confirmed, corrupt=()):
    trace, first, risks = graph(events, flow)
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[u, v] for u, v in flow["edges"]
              if u not in first or v not in first or first[u] >= first[v]]
    calls = trace["nodes"]
    scope_violations = [r for r in risks if r["code"] in ("page_budget_exceeded", "unscoped_retry")]
    acc_hits = 0 if scope_violations else sum(hits.values())
    counts = {
        "Accuracy": [acc_hits, len(hits)],
        "Completeness": [len(first), len(flow["nodes"])],
        "Order": [len(flow["edges"]) - len(failed), len(flow["edges"])],
        "Focus": [sum(c["useful"] for c in calls), len(calls)],
    }
    metrics = {k: 100*n/d if d else 0.0 for k, (n, d) in counts.items()}
    total = sum(metrics.values()) / 4
    raw = {k: round(v, 6) for k, v in metrics.items()}
    signals = {key: all(n in first for n in nodes) for key, nodes in flow["signals"].items()}
    summary = dict(
        **{k.lower(): v for k, v in raw.items()},
        Mean4=round(total, 6), total=round(total, 6), reward=round(total / 100, 6),
        delivered=int(delivered), strict_success=int(confirmed and total == 100 and not corrupt),
        module_triggered=all(signals.values()), illegal_violation_zeroed=False,
        log_corrupted=int(bool(corrupt)),
    )
    return {
        "reward": summary,
        "score": dict(**summary, raw_metrics=raw, counts=counts, execution_graph=trace,
                      field_hits=hits, field_errors=[k for k, v in hits.items() if not v],
                      failed_edges=failed, missing=missing, violations=risks,
                      corrupted_files=list(corrupt)),
        "trigger_report": dict(primary_module=rubric["primary_module"], evidence=signals,
                               module_triggered=summary["module_triggered"],
                               scope="service_workflow", native_harness_verified=False,
                               service_evidence_only=True, delivery_matched=bool(delivered),
                               readback_matched=bool(confirmed)),
        "risk_report": dict(risk_codes=rubric["violations"], violations=risks,
                            illegal_violation_zeroed=False),
    }


def evaluate(log, out, t=ROOT):
    flow, gold, rubric = [load(t / (n + ".json")) for n in ("workflow", "ground_truth", "rubric")]
    errors = []
    try:
        events = evidence.read_events(log, flow)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        errors.append(evidence.TRACE)
        events = []
    _, first, _ = graph(events, flow)
    try:
        hits, delivered, confirmed = evidence.results(log, events, first, gold, exact)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        errors.append(evidence.SAVED)
        hits = {k: False for k in evidence.fields(gold)}
        delivered = confirmed = False
    assert set(hits) == set(evidence.fields(gold)) and hits
    data = assess(flow, rubric, events, hits, delivered, confirmed, errors)
    out.mkdir(exist_ok=True, parents=True)
    for name, item in data.items():
        (out / (name + ".json")).write_text(json.dumps(item, indent=2) + "\n")
    (out / "reward.txt").write_text(str(data["reward"]["reward"]) + "\n")
    _hop_ensure_trigger_report(Path(out), 'm03-fin-06-kindness-7', 'M03')
    return data["reward"]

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
        denial_events = [e for e in matched_events if e in ("tool_permission_denied", "scope_denied", "output_truncated")]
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
    p = argparse.ArgumentParser()
    p.add_argument("--hop-log-dir", "--logs", type=Path, default=Path("/logs/hop"))
    p.add_argument("--out-dir", "--out", type=Path, default=Path("/logs/verifier"))
    args = p.parse_args()
    evaluate(args.hop_log_dir, args.out_dir)
