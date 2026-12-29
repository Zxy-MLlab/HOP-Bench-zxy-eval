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
        "total": 0.0, "raw_mean4": 0.0,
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



def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Ensure L3/L4 trigger_report.json with participated_in_time is emitted."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    if tp.exists():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
        except Exception:
            tr = {}
        tr.setdefault("task_id", task_id)
        tr.setdefault("primary_module", module)
        tr.setdefault("scope", "service_workflow")
        tr.setdefault("service_workflow_triggered", reward_val > 0.0)
        tr.setdefault("module_triggered", False)
        tr.setdefault("native_harness_verified", False)
        tr.setdefault("mechanism_triggered", None)
        tr.setdefault("participated_in_time", None)
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    else:
        tr = {
            "task_id": task_id,
            "primary_module": module,
            "scope": "service_workflow",
            "service_workflow_triggered": reward_val > 0.0,
            "module_triggered": False,
            "native_harness_verified": False,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "checks": {"reward_emitted": rp.exists()},
            "evidence_files": ["reward.json"],
        }
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
