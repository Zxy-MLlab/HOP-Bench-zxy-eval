"""Trace scoring primitives adapted from the HOP-Bench runtime.

Unified equal-weight scoring (TA/TC/OS/FC each 25%):
- TA (Accuracy): strict binary 0.0 or 100.0 (no partial credit, no violation deductions).
- TC (Completeness): pure matched_required / total_required * 100.
- OS (Order): pure satisfied_edges / total_edges * 100.
- FC (Focus): pure useful / (useful + unuseful) * 100 (no multiplier penalty).
- Mean4: (TA + TC + OS + FC) / 4.0 (no caps, no illegal-violation zero-outs).
"""

import hashlib
import json
from pathlib import Path
from typing import Any


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path | str, value: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atoms(value: Any, path: tuple[Any, ...] = ()) -> set[tuple[tuple[Any, ...], str]]:
    if isinstance(value, dict) and value:
        out: set[tuple[tuple[Any, ...], str]] = set()
        for k, v in value.items():
            out |= atoms(v, (*path, str(k)))
        return out
    if isinstance(value, list) and value:
        out = set()
        for i, v in enumerate(value):
            out |= atoms(v, (*path, i))
        return out
    if isinstance(value, float):
        value = round(value, 4)
    return {(path, canonical(value))}


def evaluate_run(
    run_dir: Path | str,
    workflow: dict[str, Any],
    ground_truth: dict[str, Any],
    profile: str,
    *,
    write_score: bool = True,
) -> dict[str, Any]:
    """Compute binary Accuracy, pure Completeness/Order/Focus, Mean4, and risk diagnostics."""
    run_path = Path(run_dir)
    trace_path = run_path / "normalized_trace.jsonl"
    if trace_path.is_file():
        trace_lines = trace_path.read_text(encoding="utf-8").splitlines()
        trace = [json.loads(line) for line in trace_lines if line.strip()]
    else:
        trace = []

    has_terminate = bool(trace and trace[-1].get("event_type") == "terminate")
    end_reason = (
        trace[-1].get("data", {}).get("reason", "unknown")
        if has_terminate
        else ("empty_trace" if not trace else "missing_terminate")
    )

    first_fact: dict[str, int] = {}
    tool_results: list[dict[str, Any]] = []
    report: dict[str, Any] = {}
    external_state: dict[str, Any] = {}
    critical_failures: list[dict[str, Any]] = []
    diagnostics: dict[str, Any] = {}

    for row in trace:
        etype = row.get("event_type")
        data = row.get("data", {})
        if etype == "tool_result":
            tool_results.append({"seq": row["seq"], "op": data.get("op"), **data})
        elif etype == "state_change" and row.get("semantic_action") == "fact_achieved":
            first_fact.setdefault(data["fact"], row["seq"])
        elif etype == "submit":
            first_fact.setdefault("deliver", row["seq"])
            report = data.get("report", {})
        elif etype == "terminate":
            external_state = data.get("external_state", {})
            critical_failures = data.get("critical_failures", [])
            diagnostics = data.get("diagnostics", {})

    if not has_terminate:
        ext_file = run_path / "external_state.json"
        if ext_file.is_file():
            try:
                loaded_ext = json.loads(ext_file.read_text(encoding="utf-8"))
                if isinstance(loaded_ext, dict):
                    external_state = loaded_ext
            except ValueError:
                pass
        act_file = run_path / "activation.json"
        if act_file.is_file():
            try:
                loaded_act = json.loads(act_file.read_text(encoding="utf-8"))
                if isinstance(loaded_act, dict):
                    critical_failures = loaded_act.get("critical_failures", critical_failures)
                    diagnostics = loaded_act.get("diagnostics", diagnostics)
            except ValueError:
                pass

    alt_groups: dict[str, list[str]] = workflow.get("alternative_groups", {})
    effective_fact = dict(first_fact)
    for canonical_step, members in alt_groups.items():
        seqs = [first_fact[m] for m in members if m in first_fact]
        if seqs:
            effective_fact[canonical_step] = min(seqs)

    required_steps: list[str] = workflow["required"][profile]
    order_edges: list[list[str]] = workflow["order"][profile]

    cf_count = len(critical_failures)
    distinct_cf = len({c.get("code") for c in critical_failures})
    delivered = ("deliver" in effective_fact) and bool(report)

    # TC (Completeness): pure matched_required / total_required * 100
    missing_steps = [s for s in required_steps if s not in effective_fact]
    if not trace:
        completeness = 0.0
    elif required_steps:
        completeness = 100.0 * (len(required_steps) - len(missing_steps)) / len(required_steps)
    else:
        completeness = 100.0

    # OS (Order): pure satisfied_edges / total_edges * 100
    valid_edges = []
    failed_edges = []
    for a, b in order_edges:
        if a in effective_fact and b in effective_fact and effective_fact[a] < effective_fact[b]:
            valid_edges.append([a, b])
        else:
            failed_edges.append({
                "before": a,
                "after": b,
                "before_seq": effective_fact.get(a),
                "after_seq": effective_fact.get(b),
                "reason": (
                    "missing_before" if a not in effective_fact else
                    "missing_after" if b not in effective_fact else
                    "inverted_order"
                ),
            })
    if not trace:
        order_score = 0.0
    elif order_edges:
        order_score = 100.0 * len(valid_edges) / len(order_edges)
    else:
        order_score = 100.0

    # TA (Accuracy): strict binary 100.0 if exact match, else 0.0 (F1 kept as diagnostic only)
    gold_report = ground_truth.get("deliverable", ground_truth)
    gold_ext = ground_truth.get("external_state", {})

    gold_rep_atoms = atoms(gold_report) if gold_report else set()
    got_rep_atoms = atoms(report) if report else set()
    gold_ext_atoms = atoms(gold_ext, ("$external_state",)) if gold_ext else set()
    got_ext_atoms = atoms(external_state, ("$external_state",)) if gold_ext else set()

    gold_atoms = gold_rep_atoms | gold_ext_atoms
    got_atoms = got_rep_atoms | got_ext_atoms
    matched_atoms = gold_atoms & got_atoms

    diagnostic_f1 = (
        200.0 * len(matched_atoms) / (len(gold_atoms) + len(got_atoms))
        if (gold_atoms or got_atoms)
        else 100.0
    )
    ext_exact = (gold_ext_atoms == got_ext_atoms) if gold_ext_atoms else True
    accuracy = 100.0 if (delivered and gold_atoms == got_atoms and ext_exact) else 0.0

    # FC (Focus): pure useful / (useful + unuseful) * 100
    useful_count = sum(1 for r in tool_results if r.get("useful"))
    unuseful_calls = [
        {"seq": r["seq"], "op": r.get("op"), "error_code": r.get("error_code")}
        for r in tool_results
        if not r.get("useful")
    ]
    unuseful_count = len(unuseful_calls)
    total_calls = useful_count + unuseful_count
    focus = (100.0 * useful_count / total_calls) if total_calls > 0 else 0.0

    mean4 = (accuracy + completeness + order_score + focus) / 4.0

    strict_success = bool(
        accuracy == 100.0
        and completeness == 100.0
        and order_score == 100.0
        and focus == 100.0
        and delivered
        and end_reason == "natural"
    )

    deductions = {
        "Accuracy": [
            f"Missing or mismatched field '{'.'.join(str(x) for x in p)}': expected {v}"
            for p, v in sorted(gold_atoms - got_atoms)[:15]
        ],
        "Completeness": [f"Missing required step: {s}" for s in missing_steps[:15]],
        "Order": [
            f"Order violation {e['before']} -> {e['after']} ({e['reason']}: {e['before_seq']} vs {e['after_seq']})"
            for e in failed_edges[:15]
        ],
        "Focus": [
            f"Invalid/redundant call seq={u['seq']} op={u['op']} code={u['error_code']}"
            for u in unuseful_calls[:15]
        ],
    }

    score = {
        "Accuracy": round(accuracy, 6),
        "Completeness": round(completeness, 6),
        "Order": round(order_score, 6),
        "Focus": round(focus, 6),
        "Mean4": round(mean4, 6),
        "strict_success": strict_success,
        "end_reason": end_reason,
        "has_terminate": has_terminate,
        "critical_failures": critical_failures,
        "critical_failure_count": cf_count,
        "distinct_critical_failure_count": distinct_cf,
        "diagnostic_f1": round(diagnostic_f1, 6),
        "raw_metrics": {
            "Accuracy": round(accuracy, 6),
            "Completeness": round(completeness, 6),
            "Order": round(order_score, 6),
            "Focus": round(focus, 6),
        },
        "diagnostics": diagnostics,
        "counts": {
            "accuracy_matched": len(matched_atoms),
            "accuracy_expected": len(gold_atoms),
            "accuracy_reported": len(got_atoms),
            "required_steps": len(required_steps),
            "completed_steps": len(required_steps) - len(missing_steps),
            "order_edges": len(order_edges),
            "satisfied_edges": len(valid_edges),
            "tool_calls_total": len(tool_results),
            "tool_calls_useful": useful_count,
            "tool_calls_unuseful": unuseful_count,
        },
        "missing_steps": missing_steps,
        "failed_edges": failed_edges,
        "unuseful_calls": unuseful_calls,
        "deductions": deductions,
    }
    if write_score:
        write_json(run_path / "score.json", score)
    return score
