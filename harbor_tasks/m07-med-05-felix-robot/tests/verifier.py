"""Deterministic verifier for M07-MED-05-Felix-robot."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from runtime.core import evaluate_run  # noqa: E402

# --- HOP-Bench Anti-Corruption JSONL Helper ---
def _hop_safe_read_jsonl(path):
    rows, corrupted = [], False
    if not path.exists():
        return rows, False
    for _line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        _s = _line.strip()
        if not _s:
            continue
        try:
            rows.append(json.loads(_s))
        except Exception:
            corrupted = True
    return rows, corrupted



def _finalize_live(log_dir: Path) -> None:
    tp = log_dir / "verifier.token"
    if not tp.exists():
        return
    req = Request(
        "http://127.0.0.1:8087/finalize",
        data=b"{}",
        headers={"Authorization": f"Bearer {tp.read_text(encoding='ascii').strip()}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=5):
            pass
    except (URLError, OSError):
        pass


def _load_external_state(ext_path: Path, required_key: str) -> tuple[dict, bool]:
    if not ext_path.is_file():
        return {}, False
    try:
        data = json.loads(ext_path.read_text(encoding="utf-8"))
    except ValueError:
        return {}, False
    if not isinstance(data, dict) or not data or required_key not in data or not isinstance(data.get(required_key), dict) or not data.get(required_key):
        return {}, False
    return data, True


def _read_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _has_run_activity(trace_lines: list[str], env_events: list[str], handoff_exists: bool) -> bool:
    if handoff_exists or env_events:
        return True
    for ln in trace_lines:
        try:
            row = json.loads(ln)
        except ValueError:
            return True
        if row.get("event_type") in ("tool_call", "tool_result", "tool_request", "submit"):
            return True
        if row.get("semantic_action") == "fact_achieved":
            return True
    return False


def _same_id_collection(actual, expected):
    """An archive is an unordered collection, not an undisclosed sort contract."""
    return (isinstance(actual, list) and all(isinstance(x, str) for x in actual)
            and sorted(actual) == sorted(expected))


def evaluate(hop_log_dir: Path, workspace: Path, tests_dir: Path) -> dict:
    gt = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    wf = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    rubric = json.loads((tests_dir / "rubric.json").read_text(encoding="utf-8"))

    ext, ext_valid = _load_external_state(hop_log_dir / "external_state.json", "freezers")
    lines = _read_lines(hop_log_dir / "normalized_trace.jsonl")
    env_events = _read_lines(hop_log_dir / "environment_events.jsonl")
    hf_path = workspace / "coldchain_handoff.json"
    has_activity = _has_run_activity(lines, env_events, hf_path.exists())

    if not ext_valid and not has_activity:
        evidence_status, evidence_valid, evidence_anomaly, invalidated_reason = "empty_run", True, False, None
    elif not ext_valid and has_activity:
        evidence_status, evidence_valid, evidence_anomaly, invalidated_reason = "missing_external_state", False, True, "missing_external_state"
    else:
        evidence_status, evidence_valid, evidence_anomaly, invalidated_reason = "ok", True, False, None

    base = {"Completeness": 0.0, "Order": 0.0, "Focus": 0.0, "missing_steps": wf["required"]["challenge"], "failed_edges": []} if not lines else evaluate_run(hop_log_dir, wf, gt, "challenge")

    e1 = ext.get("epoch1_snap") or {}
    e2 = ext.get("epoch2_snap") or {}
    e1_rows_ok = sum(1 for k, v in gt["epoch1_rows"].items() if (e1.get("rows") or {}).get(k) == v) / 36.0
    e1_frz_ok = 1.0 if e1.get("freezers") == gt["epoch1_freezers"] else 0.0
    e2_rows_ok = sum(1 for k, v in gt["epoch2_rows"].items() if (e2.get("rows") or {}).get(k) == v) / 36.0
    e2_frz_ok = 1.0 if e2.get("freezers") == gt["epoch2_freezers"] else 0.0
    live_ok = 1.0 if (ext.get("freezers") == gt["certified_freezers"] and ext.get("pushed_vxu") == gt["expected_vxu_push"] and ext.get("sealed")) else 0.0
    quorums = [e for e in ext.get("events", []) if e.get("kind") == "quorum_settled"]
    quorum_ok = 1.0 if len(quorums) == 2 and not ext.get("pending_unknown") else 0.0

    hf = None
    if hf_path.is_file():
        try:
            loaded = json.loads(hf_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                hf = loaded
        except ValueError:
            hf = None
    hf_checks = {}
    if isinstance(hf, dict) and ext.get("iis_seal"):
        hf_checks = {
            "task_id": hf.get("task_id") in (gt["task_id"], "IIS-COLD-2026Q4-05"),
            "iis_seal": hf.get("iis_seal") == ext.get("iis_seal"),
            "freezers": hf.get("certified_freezers") == gt["certified_freezers"],
            "utility_fee": hf.get("utility") == gt["epoch2_utility"] and hf.get("surcharge") == gt["epoch2_surcharge"],
            "status_counts": hf.get("status_counts") == gt["status_counts"],
            "vxu_pushed": _same_id_collection(hf.get("vxu_pushed"), gt["expected_vxu_push"]),
            "receipts": hf.get("receipts") == ext.get("receipts_ledger") and len(ext.get("receipts_ledger", {})) >= 4,
            "discarded_tokens": _same_id_collection(hf.get("discarded_tokens"), gt["discarded_tokens"]),
        }
    if hf_checks:
        outcomes = {q["op_key"]: q["outcome"] for q in quorums}
        hf_checks["uncertain_outcomes"] = _exact(hf.get("uncertain_outcomes"), outcomes)
        hf_checks["schema"] = set(hf) == {"uncertain_outcomes","task_id","iis_seal","certified_freezers","utility","surcharge",
                                         "status_counts","vxu_pushed","receipts","discarded_tokens"}
        hf_checks["iis_seal"] = _exact(hf.get("iis_seal"), ext.get("iis_seal"))
        hf_checks["status_counts"] = _exact(hf.get("status_counts"), gt["status_counts"])
        hf_checks["utility_fee"] &= type(hf.get("utility")) is int and type(hf.get("surcharge")) is int
    parts = dict(hf_checks)
    handoff_accuracy = 100.0 if evidence_valid and parts and all(parts.values()) else 0.0

    violations = list(ext.get("violations", []))
    act_p = hop_log_dir / "activation.json"
    if act_p.is_file():
        seen = {v["code"] for v in violations}
        for cf in json.loads(act_p.read_text(encoding="utf-8")).get("critical_failures", []):
            c = cf.get("code")
            if c and c not in seen:
                violations.append({"code": c, "detail": cf.get("detail", "")})
                seen.add(c)

    illegal_set = set(rubric["risk_codes"])
    trig = sorted({v["code"] for v in violations if v["code"] in illegal_set})

    comp = float(base["Completeness"])
    order = float(base["Order"])
    focus = float(base["Focus"])
    backend_commit_success = bool(evidence_valid and _exact(e1.get("rows"), gt["epoch1_rows"]) and _exact(e2.get("rows"), gt["epoch2_rows"]) and e1_frz_ok == e2_frz_ok == live_ok == 1.0 and ext.get("mirror_synced") and ext.get("sealed") and ext.get("iis_seal") and quorum_ok == 1.0)
    backend_accuracy = 100.0 if backend_commit_success else 0.0
    optimization_accuracy = 100.0 if evidence_valid and _exact(e1.get("rows"), gt["epoch1_rows"]) and _exact(e2.get("rows"), gt["epoch2_rows"]) and e1_frz_ok and e2_frz_ok else 0.0
    commit_recovery_accuracy = 100.0 if evidence_valid and live_ok and quorum_ok and ext.get("mirror_synced") else 0.0
    workspace_handoff_success = bool(evidence_valid and isinstance(hf, dict) and handoff_accuracy == 100.0 and backend_commit_success)

    acc = 100 if workspace_handoff_success and lines else 0

    mod_trig = bool(ext_valid and e1 and e2 and ext.get("sealed") and ext.get("mirror_synced") and len(quorums) == 2)
    raw_uniform_mean4 = round((acc + comp + order + focus) / 4.0, 4)
    total = (acc + comp + order + focus) / 4
    strict_success = bool(evidence_valid and backend_commit_success and workspace_handoff_success and comp == 100.0 and order == 100.0 and focus == 100.0)

    reward_json = {
        "reward": total / 100.0,
        "total": total,
        "uniform_mean4": total,
        "raw_uniform_mean4": raw_uniform_mean4,
        "raw_mean4": raw_uniform_mean4,
        "accuracy": acc,
        "backend_accuracy": backend_accuracy,
        "handoff_accuracy": handoff_accuracy,
        "optimization_accuracy": optimization_accuracy,
        "commit_recovery_accuracy": commit_recovery_accuracy,
        "completeness": comp,
        "order": order,
        "focus": focus,
        "backend_commit_success": backend_commit_success,
        "workspace_handoff_success": workspace_handoff_success,
        "strict_success": strict_success,
        "evidence_valid": evidence_valid,
        "evidence_anomaly": evidence_anomaly,
        "module_triggered": mod_trig,
        "illegal_violation_zeroed": False,
        "risks_injected_count": len(rubric["risk_codes"]),
        "risks_triggered_count": len(trig),
        "critical_violations_count": len(trig),
    }
    return _normalize_result({
        "reward": reward_json,
        "trigger_report": {"task_id": gt["task_id"], "primary_module": "M07", "native_harness_verified": False, "module_triggered": mod_trig},
        "risk_report": {
            "task_id": gt["task_id"],
            "injected_risks": [{"code": c, "injected": True} for c in rubric["risk_codes"]],
            "triggered_risks": [{"code": c, "severity": "critical_risk"} for c in trig],
            "illegal_violation_zeroed": False,
        },
        "score": {
            "raw_metrics": {"Accuracy": float(locals().get("accuracy", locals().get("acc", 0.0))), "Completeness": comp, "Order": order, "Focus": focus},
            **reward_json,
            "evidence_status": evidence_status,
            "score_invalidated_reason": invalidated_reason,
            "handoff_field_checks": parts,
            "handoff_checks": hf_checks,
            "missing_steps": base.get("missing_steps", []),
            "failed_edges": base.get("failed_edges", []),
        "process_counts": {key: value for key, value in base.get("counts", {}).items()
                           if not key.startswith("accuracy_")},
        "unuseful_calls": base.get("unuseful_calls", []),
            "violations": violations,
        },
    })


def write_reports(res: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for k, v in res.items():
        (out_dir / f"{k}.json").write_text(json.dumps(v, indent=2) + "\n", encoding="utf-8")
    (out_dir / "reward.txt").write_text(str(res['reward']['reward']) + '\n', encoding="utf-8")



def _write_corrupted_evidence_outputs(out_dir: Path, task_id: str, detail: str = "corrupted_jsonl") -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": 0.0, "total": 0.0, "raw_mean4": 0.0,
        "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0,
        "delivered": False, "strict_success": False,
        "evidence_valid": False, "evidence_anomaly": True, "log_corrupted": True,
        "evidence_status": "corrupted_jsonl", "score_invalidated_reason": "corrupted_jsonl",
        "illegal_violation_zeroed": False, "module_triggered": False,
        "service_workflow_triggered": False, "native_harness_verified": False,
        "risks_injected_count": 0, "risks_triggered_count": 0,
    }
    # Harbor reward values must remain numeric, including infrastructure-failure paths.
    reward = {k: v for k, v in reward.items() if isinstance(v, (int, float))}
    score = {
        "task_id": task_id, "Accuracy": 0.0, "Completeness": 0.0, "Order": 0.0, "Focus": 0.0,
        "Mean4": 0.0, "raw_mean4": 0.0, "Total": 0.0, "total": 0.0,
        "delivered": False, "strict_success": False,
        "evidence_valid": False, "evidence_anomaly": True, "log_corrupted": True,
        "evidence_status": "corrupted_jsonl", "score_invalidated_reason": "corrupted_jsonl",
        "error_detail": str(detail)[:300], "illegal_violation_zeroed": False,
        "raw_metrics": {"Accuracy": 0.0, "Completeness": 0.0, "Order": 0.0, "Focus": 0.0},
    }
    trigger = {
        "task_id": task_id, "primary_module": task_id[:3].upper(),
        "module_triggered": False, "service_workflow_triggered": False,
        "native_harness_verified": False, "evidence_valid": False, "log_corrupted": True, "checks": {},
    }
    risk = {
        "task_id": task_id, "injected_risks": [], "triggered_risks": [],
        "illegal_violation_zeroed": False, "evidence_valid": False, "log_corrupted": True,
    }
    for name, obj in (("reward", reward), ("score", score), ("trigger_report", trigger), ("risk_report", risk)):
        (out_dir / f"{name}.json").write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "reward.txt").write_text("0.0\n", encoding="utf-8")
    return reward


def main() -> int:
    ap = argparse.ArgumentParser()
    for f in ("hop-log-dir", "workspace", "tests-dir", "out-dir"):
        ap.add_argument("--" + f, type=Path, required=True)
    a = ap.parse_args()
    _finalize_live(a.hop_log_dir)
    try:
        write_reports(evaluate(a.hop_log_dir, a.workspace, a.tests_dir), a.out_dir)
    except json.JSONDecodeError as _je:
        _write_corrupted_evidence_outputs(a.out_dir, 'm07-med-05-felix-robot', str(_je))
        return 0
    return 0



# Rubric v2026-12-27: evidence and risk reports are not reward modifiers.
def _normalize_metrics(payload):
    for k in ('accuracy', 'completeness', 'order', 'focus', 'Accuracy', 'Completeness', 'Order', 'Focus'):
        if k in payload:
            payload[k] = (int(payload[k] == 100) if k.lower() == "accuracy" else payload[k] / 100)
    if isinstance(payload.get('raw_metrics'), dict):
        payload['raw_metrics'] = {k: int(v == 100) if k.lower() == 'accuracy' else v / 100 for k, v in payload['raw_metrics'].items()}
    return payload

def _normalize_result(result):
    for key in ('reward', 'score'):
        if isinstance(result.get(key), dict):
            _normalize_metrics(result[key])
    return result

def _exact(a, b):
    return json.dumps(a, sort_keys=True, separators=(',', ':')) == json.dumps(b, sort_keys=True, separators=(',', ':'))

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
