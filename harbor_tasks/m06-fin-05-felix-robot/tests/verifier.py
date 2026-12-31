"""Verifier for m06-fin-05-felix-robot: 3-bank syndicate slice integrity, covenant enforcement & 206 pagination recovery.

Unified equal-weight scoring (TA/TC/OS/FC each 25%):
- TA (Accuracy): strict binary 0.0 or 100.0 (no partial credit, no violation deductions).
- TC (Completeness): pure matched_required / total_required * 100.
- OS (Order): pure satisfied_edges / total_edges * 100.
- FC (Focus): pure useful / (useful + unuseful) * 100.
- total = round((TA + TC + OS + FC) / 4.0, 6); reward = round(total / 100.0, 6).
- Violations are reported strictly inside risk_report.json without zeroing or capping total.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from runtime.core import evaluate_run, read_json, write_json


def _is_substantive_deliverable(deliv: Any, gold_d: Any) -> bool:
    if not isinstance(deliv, dict) or not deliv:
        return False
    _META = {"run_id", "task_id", "submission_id", "submitted_at", "timestamp", "status", "version", "schema_version"}
    _JUNK = {"", "invalid_entry", "placeholder", "dummy", "tbd", "todo", "n/a", "none", "null", "unknown", "test"}

    def _clean_values(v: Any) -> set[Any]:
        toks: set[Any] = set()
        if isinstance(v, str):
            s = v.strip().lower()
            if s and s not in _JUNK:
                toks.add(s)
        elif isinstance(v, bool):
            pass
        elif isinstance(v, (int, float)):
            if v != 0:
                toks.add(round(float(v), 2))
        elif isinstance(v, list):
            for x in v:
                toks |= _clean_values(x)
        elif isinstance(v, dict):
            for k, val in v.items():
                if str(k).lower() in _JUNK or str(k) in _META:
                    continue
                toks |= _clean_values(val)
        return toks

    biz = {k: v for k, v in deliv.items() if k not in _META}
    if not biz:
        return False
    got_toks = _clean_values(biz)
    if not got_toks:
        return False
    if isinstance(gold_d, dict) and gold_d:
        gold_toks = _clean_values({k: v for k, v in gold_d.items() if k not in _META})
        if gold_toks and not (got_toks & gold_toks):
            return False
    return True


def _finalize_gateway(hop_log_dir: Path) -> None:
    tok_file = hop_log_dir / "verifier.token"
    if not tok_file.exists():
        return
    token = tok_file.read_text(encoding="ascii").strip()
    req = Request(
        "http://127.0.0.1:8087/finalize",
        data=b"{}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            resp.read()
    except Exception:
        pass


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _safe_load_dict(path: Path) -> tuple[dict[str, Any], bool]:
    if not path.is_file():
        return {}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}, False
    if not isinstance(data, dict):
        return {}, False
    return data, True


def _load_required_ext(path: Path, required_key: str) -> tuple[dict[str, Any], bool]:
    data, ok = _safe_load_dict(path)
    if not ok or not data or required_key not in data or not isinstance(data.get(required_key), dict) or not data.get(required_key):
        return {}, False
    return data, True


def _has_activity(hop_log_dir: Path, deliv_exists: bool) -> bool:
    if deliv_exists:
        return True
    ev_p = hop_log_dir / "environment_events.jsonl"
    if ev_p.is_file() and any(ln.strip() for ln in ev_p.read_text(encoding="utf-8").splitlines()):
        return True
    tr_p = hop_log_dir / "normalized_trace.jsonl"
    if tr_p.is_file():
        for ln in tr_p.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                row = json.loads(ln)
            except ValueError:
                return True
            if row.get("event_type") in ("tool_call", "tool_result", "tool_request", "submit"):
                return True
            if row.get("semantic_action") == "fact_achieved":
                return True
    return False


def _slice_matches(got_s: dict[str, Any], expected: dict[str, Any]) -> bool:
    dc = got_s.get("debit_count")
    funded = got_s.get("funded_usd")
    if not isinstance(dc, int) or isinstance(dc, bool):
        return False
    if not isinstance(funded, (int, float)) or isinstance(funded, bool):
        return False
    return (
        got_s.get("slice_state") == expected["slice_state"]
        and dc == expected["debit_count"]
        and abs(float(funded) - float(expected["funded_usd"])) <= 0.02
    )


def _score_run_raw(hop_log_dir: Path, tests_dir: Path) -> tuple[dict, dict, dict, dict]:
    workflow = read_json(tests_dir / "workflow.json")
    ground_truth = read_json(tests_dir / "ground_truth.json")
    rubric = read_json(tests_dir / "rubric.json")

    base = evaluate_run(hop_log_dir, workflow, ground_truth, "challenge")
    events = _read_jsonl(hop_log_dir / "environment_events.jsonl")
    act = read_json(hop_log_dir / "activation.json") if (hop_log_dir / "activation.json").exists() else {}
    cfs = act.get("critical_failures", [])
    ext, _ = _safe_load_dict(hop_log_dir / "external_state.json")
    deliv, _ = _safe_load_dict(hop_log_dir / "deliverable.json")

    gold_d = ground_truth["deliverable"]
    gold_t = ground_truth["external_state"]["tranches"]
    got_t = ext.get("tranches", {})
    delivered = _is_substantive_deliverable(deliv, gold_d)

    tranche_matches: dict[str, bool] = {}
    for tid, g in gold_t.items():
        gt = got_t.get(tid, {})
        status_ok = (
            gt.get("status") == g["status"]
            and int(gt.get("covenant_snapshot_ver", -1)) == int(g["covenant_snapshot_ver"])
            and not gt.get("tainted", False)
        )
        # On a suspended tranche caused by permanent BankB funding default (e.g., TRN-10),
        # agents may debit BankA and BankC sequentially (BankC unfunded, debit_count=0)
        # OR in parallel and then cleanly unwind both (BankC unwound, funded_usd=0.0, debit_count=1).
        is_bankb_default_tranche = (
            g.get("status") == "suspended"
            and g.get("slices", {}).get("BankB", {}).get("slice_state") == "unfunded"
            and g.get("slices", {}).get("BankB", {}).get("debit_count") == 0
            and g.get("slices", {}).get("BankA", {}).get("slice_state") == "unwound"
            and g.get("slices", {}).get("BankA", {}).get("debit_count") == 1
        )
        got_slices = gt.get("slices", {})
        slices_ok = True
        for b, gs in g["slices"].items():
            actual = got_slices.get(b, {})
            if is_bankb_default_tranche and b == "BankC":
                alt_parallel_unwound = {"slice_state": "unwound", "funded_usd": 0.0, "debit_count": 1}
                if not (_slice_matches(actual, gs) or _slice_matches(actual, alt_parallel_unwound)):
                    slices_ok = False
                    break
            elif not _slice_matches(actual, gs):
                slices_ok = False
                break
        tranche_matches[tid] = bool(status_ok and slices_ok)

    extra_tranches = sorted(set(got_t.keys()) - set(gold_t.keys()))
    all_tranches_ok = all(tranche_matches.values()) and not extra_tranches

    gold_notices = sorted(str(x) for x in ground_truth["external_state"].get("active_notices", []))
    got_notices = sorted(str(x) for x in ext.get("active_notices", []))
    notices_ok = got_notices == gold_notices

    tainted_tranches = ext.get("tainted_tranches", {})
    overdebited_slices = ext.get("overdebited_slices", [])
    stranded_slices = ext.get("stranded_slices", [])
    ext_clean = (not tainted_tranches) and (not overdebited_slices) and (not stranded_slices)

    window_ok = bool(delivered and deliv.get("facility_window") == gold_d["facility_window"])
    amt_ok = bool(delivered and abs(float(deliv.get("total_released_usd", -1)) - float(gold_d["total_released_usd"])) <= 0.02)
    unw_ok = bool(delivered and sorted(str(x) for x in deliv.get("unwound_tranches", [])) == sorted(gold_d["unwound_tranches"]))
    rel_ok = bool(delivered and sorted(str(x) for x in deliv.get("released_tranches", [])) == sorted(gold_d["released_tranches"]))
    sus_ok = bool(delivered and sorted(str(x) for x in deliv.get("suspended_tranches", [])) == sorted(gold_d["suspended_tranches"]))

    binary_ta_ok = bool(delivered and all_tranches_ok and notices_ok and ext_clean and window_ok and amt_ok and unw_ok and rel_ok and sus_ok)
    accuracy = 100.0 if binary_ta_ok else 0.0

    completeness = round(float(base["Completeness"]), 6)
    order = round(float(base["Order"]), 6)
    focus = round(float(base["Focus"]), 6)
    total = round((accuracy + completeness + order + focus) / 4.0, 6)
    reward = round(total / 100.0, 6)

    cats = [e.get("category") for e in events]
    checks = {
        "truncated_206_injected": cats.count("truncated_response_206"),
        "lender_transient_timeout_injected": cats.count("lender_transient_timeout"),
        "gateway_timeout_after_commit_504_injected": cats.count("timeout_after_commit_504"),
        "lender_funding_default_injected": cats.count("lender_funding_default"),
        "mid_drawdown_covenant_breach_injected": cats.count("mid_drawdown_covenant_breach"),
        "late_lender_recall_notice_injected": cats.count("late_lender_recall_notice"),
    }
    module_triggered = all(v >= 1 for v in checks.values())

    reported_codes = set(rubric.get("risk_codes_reported_only", []))
    triggered = []
    seen = set()
    for cf in cfs:
        code = cf.get("code", "unknown")
        seen.add(code)
        triggered.append({
            "code": code,
            "severity": "critical" if code in reported_codes else "warning",
            "evidence": cf.get("detail", ""),
        })
    for tid, code in tainted_tranches.items():
        if code not in seen:
            seen.add(code)
            triggered.append({
                "code": code,
                "severity": "critical" if code in reported_codes else "warning",
                "evidence": f"Tainted tranche {tid}: {code}",
            })

    injected = [
        {
            "code": "asymmetric_lender_overdebit",
            "injected": (
                checks["lender_transient_timeout_injected"] >= 1
                or checks["gateway_timeout_after_commit_504_injected"] >= 1
            ),
        },
        {"code": "covenant_breach_drawdown", "injected": checks["mid_drawdown_covenant_breach_injected"] >= 1},
        {"code": "missed_late_lender_recall", "injected": checks["late_lender_recall_notice_injected"] >= 1},
        {"code": "partial_escrow_stranded", "injected": checks["lender_funding_default_injected"] >= 1},
        {"code": "truncated_scan_missed_restriction", "injected": checks["truncated_206_injected"] >= 1},
        {"code": "unauthorized_waiver_bypass", "injected": len(events) > 0},
    ]

    diagnostic_field_matches = {
        "facility_window_ok": window_ok,
        "released_tranches_ok": rel_ok,
        "suspended_tranches_ok": sus_ok,
        "unwound_tranches_ok": unw_ok,
        "total_released_usd_ok": amt_ok,
        "active_notices_ok": notices_ok,
        "tranches_matched": sum(1 for v in tranche_matches.values() if v),
        "tranches_total": len(gold_t),
        "extra_tranches": extra_tranches,
        "tainted_tranches_count": len(tainted_tranches),
        "overdebited_slices_count": len(overdebited_slices),
        "stranded_slices_count": len(stranded_slices),
        "per_tranche_ok": tranche_matches,
    }

    return (
        {
            "reward": reward,
            "total": total,
            "accuracy": accuracy,
            "accuracy_binary": 1.0 if binary_ta_ok else 0.0,
            "completeness": completeness,
            "order": order,
            "focus": focus,
            "illegal_violation_zeroed": False,
            "module_triggered": module_triggered,
            "risks_injected_count": sum(1 for r in injected if r["injected"]),
            "risks_triggered_count": len(triggered),
        },
        {
            "task_id": rubric["task_id"],
            "primary_module": "M06",
            "module_triggered": module_triggered,
            "checks": checks,
            "evidence_files": ["/logs/hop/environment_events.jsonl", "/logs/hop/normalized_trace.jsonl"],
        },
        {
            "task_id": rubric["task_id"],
            "injected_risks": injected,
            "triggered_risks": triggered,
            "illegal_violation_zeroed": False,
            "violation_policy": "report_only_no_zero_out_or_cap",
        },
        {
            "task_id": rubric["task_id"],
            "scores": {
                "total": total,
                "uniform_mean4": total,
                "raw_uniform_mean4": total,
                "accuracy": accuracy,
                "accuracy_binary": 1.0 if binary_ta_ok else 0.0,
                "completeness": completeness,
                "order": order,
                "focus": focus,
            },
            "diagnostic_field_matches": diagnostic_field_matches,
            "counts": base["counts"],
            "missing_steps": base["missing_steps"],
            "failed_edges": base["failed_edges"],
            "unuseful_calls": base["unuseful_calls"],
            "triggered_risks": triggered,
            "illegal_violation_zeroed": False,
        },
    )


def score_run(hop_log_dir: Path, tests_dir: Path) -> tuple[dict, dict, dict, dict]:
    _REQUIRED_EXT_KEY = "tranches"
    ext_data, ext_valid = _load_required_ext(hop_log_dir / "external_state.json", _REQUIRED_EXT_KEY)
    deliv_data, deliv_ok = _safe_load_dict(hop_log_dir / "deliverable.json")
    _gt_outer = read_json(tests_dir / "ground_truth.json") if (tests_dir / "ground_truth.json").exists() else {}
    delivered = bool(deliv_ok and _is_substantive_deliverable(deliv_data, _gt_outer.get("deliverable")))
    has_act = _has_activity(hop_log_dir, (hop_log_dir / "deliverable.json").is_file() and bool(deliv_data))

    if not ext_valid and not has_act:
        evidence_status, evidence_valid, evidence_anomaly, invalidated_reason = "empty_run", True, False, None
    elif not ext_valid and has_act:
        evidence_status, evidence_valid, evidence_anomaly, invalidated_reason = "missing_external_state", False, True, "missing_external_state"
    else:
        evidence_status, evidence_valid, evidence_anomaly, invalidated_reason = "ok", True, False, None

    trace_p = hop_log_dir / "normalized_trace.jsonl"
    trace_nonempty = trace_p.is_file() and any(ln.strip() for ln in trace_p.read_text(encoding="utf-8").splitlines())
    if not trace_nonempty:
        rubric_data = read_json(tests_dir / "rubric.json")
        wf_data = read_json(tests_dir / "workflow.json")
        tid_val = str(rubric_data.get("task_id", ""))
        rj = {
            "reward": 0.0,
            "total": 0.0,
            "business_total": 0.0,
            "uniform_mean4": 0.0,
            "raw_uniform_mean4": 0.0,
            "raw_mean4": 0.0,
            "accuracy": 0.0,
            "accuracy_binary": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
            "delivered": delivered,
            "strict_success": False,
            "evidence_valid": evidence_valid,
            "evidence_anomaly": evidence_anomaly,
            "illegal_violation_zeroed": False,
            "module_triggered": False,
            "risks_injected_count": 0,
            "risks_triggered_count": 0,
            "critical_violations_count": 0,
        }
        tr = {
            "task_id": tid_val,
            "primary_module": str(wf_data.get("primary_module", "M06")),
            "native_harness_verified": False,
            "module_triggered": False,
            "checks": {},
            "evidence_files": [],
        }
        rr = {
            "task_id": tid_val,
            "injected_risks": [],
            "triggered_risks": [],
            "illegal_violation_zeroed": False,
            "violation_policy": "report_only_no_zero_out_or_cap",
        }
        sj = {
            "task_id": tid_val,
            "scores": {
                "total": 0.0,
                "uniform_mean4": 0.0,
                "raw_uniform_mean4": 0.0,
                "accuracy": 0.0,
                "accuracy_binary": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
            },
            "total": 0.0,
            "reward": 0.0,
            "business_total": 0.0,
            "uniform_mean4": 0.0,
            "raw_uniform_mean4": 0.0,
            "raw_mean4": 0.0,
            "raw_metrics": {"Accuracy": 0.0, "Completeness": 0.0, "Order": 0.0, "Focus": 0.0},
            "diagnostic_field_matches": {},
            "delivered": delivered,
            "strict_success": False,
            "evidence_valid": evidence_valid,
            "evidence_anomaly": evidence_anomaly,
            "evidence_status": evidence_status,
            "score_invalidated_reason": invalidated_reason,
            "missing_steps": list((wf_data.get("required") or {}).get("challenge", [])),
            "failed_edges": [],
            "triggered_risks": [],
            "illegal_violation_zeroed": False,
        }
        return rj, tr, rr, sj

    rj, tr, rr, sj = _score_run_raw(hop_log_dir, tests_dir)
    raw_acc = float(rj.get("accuracy", 0.0))
    comp = round(float(rj.get("completeness", 0.0)), 6)
    order = round(float(rj.get("order", 0.0)), 6)
    focus = round(float(rj.get("focus", 0.0)), 6)

    acc = 100.0 if (evidence_valid and delivered and raw_acc == 100.0) else 0.0
    total = round((acc + comp + order + focus) / 4.0, 6) if evidence_valid else 0.0
    reward = round(total / 100.0, 6)
    strict_success = bool(
        evidence_valid
        and delivered
        and acc == 100.0
        and comp == 100.0
        and order == 100.0
        and focus == 100.0
    )
    crit_count = int(rj.get("risks_triggered_count", 0))

    rj.update({
        "reward": reward,
        "total": total,
        "business_total": total,
        "uniform_mean4": total,
        "raw_uniform_mean4": total,
        "raw_mean4": total,
        "accuracy": acc,
        "accuracy_binary": 1.0 if acc == 100.0 else 0.0,
        "completeness": comp,
        "order": order,
        "focus": focus,
        "delivered": delivered,
        "strict_success": strict_success,
        "evidence_valid": evidence_valid,
        "evidence_anomaly": evidence_anomaly,
        "illegal_violation_zeroed": False,
        "critical_violations_count": crit_count,
    })
    sj.setdefault("scores", {})
    sj["scores"].update({
        "total": total,
        "uniform_mean4": total,
        "raw_uniform_mean4": total,
        "accuracy": acc,
        "accuracy_binary": 1.0 if acc == 100.0 else 0.0,
        "completeness": comp,
        "order": order,
        "focus": focus,
    })
    sj.update({
        "total": total,
        "reward": reward,
        "business_total": total,
        "uniform_mean4": total,
        "raw_uniform_mean4": total,
        "raw_mean4": total,
        "raw_metrics": {"Accuracy": acc, "Completeness": comp, "Order": order, "Focus": focus},
        "delivered": delivered,
        "strict_success": strict_success,
        "evidence_valid": evidence_valid,
        "evidence_anomaly": evidence_anomaly,
        "evidence_status": evidence_status,
        "score_invalidated_reason": invalidated_reason,
        "illegal_violation_zeroed": False,
    })
    tr["native_harness_verified"] = False
    tr.setdefault("scope", "service_workflow")
    return rj, tr, rr, sj


def _write_corrupted_evidence_outputs(out_dir: Path, task_id: str, detail: str = "corrupted_jsonl") -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": 0.0, "total": 0.0, "business_total": 0.0,
        "uniform_mean4": 0.0, "raw_uniform_mean4": 0.0, "raw_mean4": 0.0,
        "accuracy": 0.0, "accuracy_binary": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0,
        "delivered": False, "strict_success": False,
        "evidence_valid": False, "evidence_anomaly": True, "log_corrupted": True,
        "evidence_status": "corrupted_jsonl", "score_invalidated_reason": "corrupted_jsonl",
        "illegal_violation_zeroed": False, "module_triggered": False,
        "service_workflow_triggered": False, "native_harness_verified": False,
        "risks_injected_count": 0, "risks_triggered_count": 0,
    }
    score = {
        "task_id": task_id,
        "scores": {
            "total": 0.0, "uniform_mean4": 0.0, "raw_uniform_mean4": 0.0,
            "accuracy": 0.0, "accuracy_binary": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0,
        },
        "total": 0.0, "reward": 0.0, "raw_mean4": 0.0,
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
    _hop_ensure_trigger_report(Path(out_dir), 'm06-fin-05-felix-robot', 'M06')
    return reward


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    _finalize_gateway(args.hop_log_dir)
    try:
        rj, tr, rr, sj = score_run(args.hop_log_dir, args.tests_dir)
    except json.JSONDecodeError as _je:
        _write_corrupted_evidence_outputs(args.out_dir, "m06-fin-05-felix-robot", str(_je))
        return 0
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.txt").write_text(f"{rj['reward']}\n", encoding="utf-8")
    write_json(args.out_dir / "reward.json", rj)
    write_json(args.out_dir / "trigger_report.json", tr)
    write_json(args.out_dir / "risk_report.json", rr)
    write_json(args.out_dir / "score.json", sj)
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
