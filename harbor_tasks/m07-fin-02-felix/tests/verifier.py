"""Score the finalized verified margin ledger and durable publication and successful, causally ordered actions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def exact_json(left, right):
    # Object key order is immaterial. Array order, field sets and JSON scalar
    # types are contractual (in Python, True == 1 and 1.0 == 1).
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def expectations(gold, workflow, baseline):
    required = workflow["required"]["challenge"]
    edges = workflow["order"]["challenge"]
    report, state = gold["deliverable"], gold["external_state"]
    if baseline:
        # These fixtures are freshly loaded for each evaluation. Only the late
        # clearing notice is disabled. The ordinary async retries still apply.
        patch = gold["baseline_overrides"]
        rid = patch["account"]
        for ledger in ("reconciled_ledger", "published_ledger"):
            state[ledger][rid].update(patch["ledger_fields"])
        state["source_versions"][rid] = patch["ledger_fields"]["applied_version"]
        report["summary_counts"].update(patch["summary_counts"])
        report["shortfall_accounts"] = patch["shortfall_accounts"]
        omit = set(workflow["baseline"]["omit_nodes"])
        required = [node for node in required if node not in omit]
        edges = [edge for edge in edges if omit.isdisjoint(edge)] + workflow["baseline"]["add_edges"]
    return report, state, required, edges


def score_run(log_dir: Path, tests_dir: Path):
    gold = read_json(tests_dir / "ground_truth.json")
    workflow = read_json(tests_dir / "workflow.json")
    task_id = workflow["task_id"]
    baseline = False
    evidence_status = "ok"
    trace, events, external, report = [], [], {}, {}
    try:
        trace = rows(log_dir / "normalized_trace.jsonl")
        events = rows(log_dir / "environment_events.jsonl")
        if any(not isinstance(row, dict) for row in trace + events):
            raise ValueError("Non-object evidence row")
        if trace:
            if any(not isinstance(row.get("data"), dict) or type(row.get("seq")) is not int for row in trace):
                raise ValueError("Invalid trace row")
            start = trace[0]
            if (start.get("semantic_action") != "task_start" or start["data"].get("task_id") != task_id
                    or start["data"].get("profile") not in ("baseline", "challenge")):
                raise ValueError("Missing service profile")
            baseline = start["data"]["profile"] == "baseline"
            if any(row.get("semantic_action") == "fact_achieved" and not isinstance(row["data"].get("fact"), str)
                   for row in trace):
                raise ValueError("Invalid workflow fact")
        if (log_dir / "external_state.json").exists():
            external = read_json(log_dir / "external_state.json")
        if (log_dir / "deliverable.json").exists():
            report = read_json(log_dir / "deliverable.json")
        if not trace and not report:
            evidence_status = "empty_run"
        elif not trace or trace[-1].get("event_type") != "terminate":
            evidence_status = "incomplete_trace"
        elif not isinstance(external, dict) or not isinstance(external.get("reconciled_ledger"), dict) or not isinstance(external.get("published_ledger"), dict):
            evidence_status = "missing_external_state"
    except (OSError, ValueError, TypeError):
        evidence_status = "corrupted_evidence"
        trace, events, external, report = [], [], {}, {}

    evidence_valid = evidence_status in {"ok", "empty_run"}
    first_fact = {}
    results = []
    failures = []
    submitted = None
    if evidence_valid:
        for row in trace:
            data = row.get("data", {})
            if row.get("event_type") == "state_change" and row.get("semantic_action") == "fact_achieved":
                first_fact.setdefault(data["fact"], row["seq"])
            elif row.get("event_type") == "tool_result":
                results.append(row)
            elif row.get("event_type") == "submit":
                submitted = data.get("report")
            elif row.get("event_type") == "terminate":
                failures = data.get("critical_failures", [])

    expected, expected_state, required, edges = expectations(gold, workflow, baseline)
    delivered = (isinstance(report, dict) and exact_json(report, submitted) and report.keys() == expected.keys()
                 and isinstance(external, dict) and exact_json(external.get("publication_count"), 1)
                 and external.get("publication_verified") is True)
    report_correct = delivered and exact_json(report, expected)
    terminal_state = trace[-1]["data"].get("external_state") if trace else None
    state_correct = exact_json(external, expected_state) and exact_json(external, terminal_state)
    accuracy = int(evidence_valid and report_correct and state_correct)
    achieved = [node for node in required if node in first_fact]
    failed_edges = [[a, b] for a, b in edges if not (a in first_fact and b in first_fact and first_fact[a] < first_fact[b])]
    useful = sum(bool(row.get("data", {}).get("useful")) for row in results)
    counts = {
        "accuracy": [accuracy, 1],
        "completeness": [len(achieved), len(required)],
        "order": [len(edges) - len(failed_edges), len(edges)],
        "focus": [useful, len(results)],
    }
    ratios = {key: n / d if d else 0.0 for key, (n, d) in counts.items()}
    reward = sum(ratios.values()) / 4 if evidence_valid else 0.0
    risks = [{"code": entry.get("code"), "evidence": entry.get("detail"), "seq": entry.get("seq")} for entry in failures]
    categories = [entry.get("category") for entry in events]
    checks = {name: categories.count(name) for name in ("partial_timeout", "version_mutation", "stale_late_response", "readback_invalidated", "ledger_verified", "published")}
    service_triggered = all(checks[name] > 0 for name in ("readback_invalidated", "ledger_verified", "published"))
    trigger = {"task_id": task_id, "primary_module": "M07", "scope": "service_workflow", "service_workflow_triggered": service_triggered, "module_triggered": False, "native_harness_verified": False, "mechanism_triggered": None, "participated_in_time": None, "checks": checks, "evidence_files": ["environment_events.jsonl", "normalized_trace.jsonl"]}
    risk = {"task_id": task_id, "triggered_risks": risks, "illegal_violation_zeroed": False}
    # Harbor treats every reward.json field as a metric. Keep the machine
    # contract unitless and put percentages and diagnostics in the report.
    reward_json = {
        "reward": reward, "task_accuracy": accuracy, "completeness": ratios["completeness"],
        "order": ratios["order"], "focus": ratios["focus"],
    }
    missing = [node for node in required if node not in first_fact]
    score = {
        "task_id": task_id, "primary_module": "M07", "drift_enabled": not baseline,
        "scores": {**reward_json, "accuracy": accuracy, "total": reward},
        "raw_metrics": {key.capitalize(): value for key, value in ratios.items()},
        "Mean4": reward * 100, "raw_mean4": reward * 100, "counts": counts, "task_accuracy": accuracy,
        "evidence_status": evidence_status, "evidence_valid": evidence_valid, "log_corrupted": not evidence_valid,
        "delivered": delivered, "report_correct": report_correct, "external_state_correct": state_correct,
        "strict_success": reward == 1.0, "matched_nodes": achieved, "missing_steps": missing,
        "missing_nodes": missing, "failed_edges": failed_edges, "triggered_risks": risks,
        "illegal_violation_zeroed": False, "service_workflow_triggered": service_triggered,
    }
    return reward_json, trigger, risk, score


def write_reports(out_dir: Path, result):
    reward, trigger, risk, score = result
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in (("reward", reward), ("trigger_report", trigger), ("risk_report", risk),
                          ("score", score), ("verifier_report", score)):
        (out_dir / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hop-log-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--service-url", default="http://127.0.0.1:8087")
    parser.add_argument("--tests-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    token_file = args.hop_log_dir / "verifier.token"
    if token_file.exists():
        token = token_file.read_text(encoding="ascii").strip()
        request = Request(args.service_url.rstrip("/") + "/finalize", data=b"{}", headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=10) as response:
                response.read()
        except OSError:
            # Incomplete or missing trace is reported explicitly by score_run.
            pass
    write_reports(args.out_dir, score_run(args.hop_log_dir, args.tests_dir))
    return 0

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
    raise SystemExit(main())
