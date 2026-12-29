"""Grade only the service journal, independently of the agent workspace."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def strict_equal(actual, expected):
    """Recursive exact match including Python types, dict key sets, and list order."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            strict_equal(actual[k], expected[k]) for k in expected
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            strict_equal(a, e) for a, e in zip(actual, expected)
        )
    return actual == expected


def fraction(actual, expected):
    """Diagnostic-only partial similarity ratio for per-field inspection."""
    if type(actual) is not type(expected):
        return 0.0
    if isinstance(expected, list):
        return fraction(dict(enumerate(actual)), dict(enumerate(expected)))
    if isinstance(expected, dict):
        keys = actual.keys() | expected.keys()
        return (sum(fraction(actual[k], expected[k]) for k in actual.keys() & expected.keys())
                / len(keys)) if keys else 1.0
    return float(actual == expected)


def _safe_load_rows(path):
    if not path.exists():
        return [], True
    raw = path.read_text(encoding="utf-8", errors="replace")
    if not raw.strip():
        return [], True
    rows = []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except Exception:
            return [], False
        if not isinstance(obj, dict):
            return [], False
        rows.append(obj)
    return rows, True


def _write_all(out, summary, score, trigger, risk, trace, events, callbacks, audit):
    out.mkdir(parents=True, exist_ok=True)
    (out / "correlation_trace.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in callbacks), encoding="utf-8"
    )
    (out / "consistency_audit.json").write_text(
        json.dumps(audit, indent=2) + "\n", encoding="utf-8"
    )
    for name, obj in [("reward", summary), ("score", score), ("trigger_report", trigger), ("risk_report", risk)]:
        (out / (name + ".json")).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    for name, records in [("normalized_trace", trace), ("environment_events", events)]:
        (out / (name + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    (out / "reward.txt").write_text(f"{summary['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(out), 'm07-fin-14-zhanghan510', 'M07')


def verify(log_dir, out):
    wf, gt, rules = map(load, ("workflow.json", "ground_truth.json", "rubric.json"))
    required = wf["nodes"]
    edges = wf["edges"]
    path = Path(log_dir) / "raw_trace.jsonl"
    out = Path(out)
    rows, trace_ok = _safe_load_rows(path)
    if not trace_ok:
        summary = dict(total=0.0, reward=0.0, raw_mean4=0.0, delivered=False, strict_success=False,
                       evidence_valid=False, evidence_anomaly=True,
                       module_triggered=False, service_workflow_triggered=False, native_harness_verified=False,
                       illegal_violation_zeroed=False, risks_triggered_count=0, risks_injected_count=0,
                       accuracy=0.0, completeness=0.0, order=0.0, focus=0.0)
        score = dict(task_id=rules["task_id"], Accuracy=0.0, Completeness=0.0, Order=0.0, Focus=0.0,
                     raw_metrics=dict(Accuracy=0.0, Completeness=0.0, Order=0.0, Focus=0.0),
                     raw_mean4=0.0, Total=0.0, Mean4=0.0, delivered=False, strict_success=False,
                     evidence_valid=False, evidence_anomaly=True, evidence_status="corrupted_jsonl",
                     score_invalidated_reason="corrupted_jsonl",
                     diagnostic_field_matches={}, diagnostics=dict(deliverable_exact=False, external_state_exact=False),
                     external_state_accuracy=0.0, critical_failures=[],
                     illegal_violation_zeroed=False, missing_steps=list(required), failed_edges=edges,
                     counts=dict(tool_calls_total=0, tool_calls_useful=0))
        trigger = dict(task_id=rules["task_id"], primary_module=rules["task_id"][:3].upper(),
                       scope="service_workflow", module_triggered=False, service_workflow_triggered=False,
                       native_harness_verified=False, checks={e: False for e in rules["trigger_events"]},
                       steps={s: None for s in rules["trigger_steps"]},
                       evidence_files=["normalized_trace.jsonl", "environment_events.jsonl",
                                       "correlation_trace.jsonl", "consistency_audit.json"])
        risk = dict(injected_risks=[], triggered_risks=[], illegal_violation_zeroed=False)
        audit = dict(attempt_order=[], adopted=None, quarantined=None, published=None, published_rev=None,
                     addenda_seen=[], report_matches=False, register_correct=False, inspections=[])
        _write_all(out, summary, score, trigger, risk, [], [], [], audit)
        return summary

    hits, events, failures, trace = {}, [], [], []
    report = None
    published_rev = None
    addenda_seen = []
    for n, row in enumerate(rows, 1):
        steps = row.get("step") if isinstance(row.get("step"), list) else [row.get("step")]
        new = [s for s in steps if s and s not in hits and (s in required or s.endswith("_p2") or s.endswith("_v2"))]
        hits.update({s: n for s in new})
        if "deliver" in new:
            report = (row.get("args") or {}).get("report")
        if row.get("op") == "publish" and isinstance(row.get("result"), dict) and row["result"].get("published"):
            published_rev = row["result"].get("rev")
        if row.get("op") == "inspect" and isinstance(row.get("result"), dict):
            for notice in row["result"].get("notices") or []:
                nid = notice.get("id")
                if nid and nid not in addenda_seen:
                    addenda_seen.append(nid)

        row_events = row.get("events")
        if isinstance(row_events, list) and row_events:
            for ev in row_events:
                events.append(dict(seq=n, event_id=ev, response=row.get("result")))
        elif row.get("event"):
            events.append(dict(seq=n, event_id=row["event"], response=row.get("result")))

        row_risks = row.get("risks")
        if isinstance(row_risks, list) and row_risks:
            for r_obj in row_risks:
                if isinstance(r_obj, dict) and r_obj.get("code"):
                    entry = dict(seq=n, code=r_obj["code"], op=row.get("op"), evidence=row.get("args"))
                    if r_obj.get("detail"):
                        entry["detail"] = r_obj["detail"]
                    failures.append(entry)
        elif row.get("error"):
            failures.append(dict(seq=n, code=row["error"], op=row.get("op"), evidence=row.get("args")))

        trace.append(dict(seq=n, call_id=f"hop-{n}", event_type="tool_result",
                          semantic_action=row.get("op"),
                          status="error" if row.get("error") else "ok",
                          data=dict(op=row.get("op"), args=row.get("args"), useful=bool(new),
                                    error_code=row.get("error"),
                                    risk_codes=[r.get("code") for r in (row_risks or []) if isinstance(r, dict)],
                                    steps=new)))

    truncated_evidence = bool("deliver" in hits and len(rows) <= 1 and len(hits) < len(required))
    evidence_valid = not truncated_evidence
    evidence_anomaly = truncated_evidence

    state = rows[-1].get("external_state", {}) if rows else {}
    diagnostic_field_matches = {}
    ext_exact_count = 0
    ext_total_count = 0
    for name in rules["diagnostic_fields"]:
        external = name.startswith("external.")
        key = name.split(".")[-1]
        expected = gt["external_state" if external else "deliverable"][key]
        obj = state if external else report
        present = isinstance(obj, dict) and key in obj
        exact = bool(present and strict_equal(obj[key], expected))
        ratio = round(fraction(obj[key], expected), 6) if present else 0.0
        diagnostic_field_matches[name] = dict(exact=exact, fraction=ratio, present=present)
        if external:
            ext_total_count += 1
            if exact:
                ext_exact_count += 1
    ext_acc = round(100.0 * ext_exact_count / ext_total_count, 6) if ext_total_count else 0.0

    delivered = bool(isinstance(report, dict) and report.keys() == gt["deliverable"].keys())
    deliverable_exact = bool(delivered and strict_equal(report, gt["deliverable"]))
    external_state_exact = strict_equal(state, gt["external_state"])
    ta_binary = 1.0 if (evidence_valid and deliverable_exact and external_state_exact) else 0.0

    illegal = [f for f in failures if f["code"] in rules["illegal_violation_codes"]]
    failed = [[a, b] for a, b in edges if a not in hits or b not in hits or hits[a] >= hits[b]]
    useful = sum(t["data"]["useful"] for t in trace)

    if not evidence_valid:
        acc_raw = comp_raw = order_raw = focus_raw = 0.0
    else:
        acc_raw = 100.0 * ta_binary
        hits_req = {k: v for k, v in hits.items() if k in required}
        comp_raw = 100.0 * len(hits_req) / len(required)
        order_raw = 100.0 * (len(edges) - len(failed)) / len(edges)
        focus_raw = 100.0 * useful / max(1, len(rows))

    total = round((acc_raw + comp_raw + order_raw + focus_raw) / 4.0, 6)
    reward = round(total / 100.0, 6)
    dimensions = dict(
        Accuracy=round(acc_raw, 6),
        Completeness=round(comp_raw, 6),
        Order=round(order_raw, 6),
        Focus=round(focus_raw, 6),
    )
    strict_ok = bool(evidence_valid and deliverable_exact and external_state_exact and total >= 100.0)

    observed = {e["event_id"] for e in events}
    triggered = (set(rules["trigger_events"]) <= observed and set(rules["trigger_steps"]) <= hits.keys())
    summary = dict(
        total=total,
        reward=reward,
        raw_mean4=total,
        delivered=delivered,
        strict_success=strict_ok,
        evidence_valid=evidence_valid,
        evidence_anomaly=evidence_anomaly,
        module_triggered=bool(triggered),
        service_workflow_triggered=bool(triggered),
        native_harness_verified=False,
        illegal_violation_zeroed=False,
        risks_triggered_count=len(failures),
        risks_injected_count=len(observed & set(rules["trigger_events"])),
        accuracy=1.0 if acc_raw == 100.0 else 0.0,
        completeness=round(comp_raw / 100.0, 6),
        order=round(order_raw / 100.0, 6),
        focus=round(focus_raw / 100.0, 6),
    )
    diagnostics = dict(
        deliverable_exact=deliverable_exact,
        external_state_exact=external_state_exact,
        missing_deliverable_keys=sorted(set(gt["deliverable"]) - set(report)) if isinstance(report, dict) else sorted(gt["deliverable"]),
        extra_deliverable_keys=sorted(set(report) - set(gt["deliverable"])) if isinstance(report, dict) else [],
        missing_external_keys=sorted(set(gt["external_state"]) - set(state)) if isinstance(state, dict) else sorted(gt["external_state"]),
        extra_external_keys=sorted(set(state) - set(gt["external_state"])) if isinstance(state, dict) else [],
    )
    score = dict(
        task_id=rules["task_id"],
        **dimensions,
        raw_metrics=dict(dimensions),
        raw_mean4=total,
        Total=total,
        Mean4=total,
        delivered=delivered,
        strict_success=strict_ok,
        evidence_valid=evidence_valid,
        evidence_anomaly=evidence_anomaly,
        evidence_status=("truncated_trace" if truncated_evidence else ("ok" if rows else "empty_run")),
        score_invalidated_reason=("truncated_trace" if truncated_evidence else None),
        external_state_accuracy=ext_acc,
        diagnostic_field_matches=diagnostic_field_matches,
        diagnostics=diagnostics,
        critical_failures=illegal,
        illegal_violation_zeroed=False,
        missing_steps=sorted(set(required) - hits.keys()),
        failed_edges=failed,
        counts=dict(tool_calls_total=len(trace), tool_calls_useful=useful),
    )
    trigger = dict(
        task_id=rules["task_id"],
        primary_module=rules["task_id"][:3].upper(),
        scope="service_workflow",
        module_triggered=bool(triggered),
        service_workflow_triggered=bool(triggered),
        native_harness_verified=False,
        checks={e: e in observed for e in rules["trigger_events"]},
        steps={s: hits.get(s) for s in rules["trigger_steps"]},
        evidence_files=["normalized_trace.jsonl", "environment_events.jsonl",
                        "correlation_trace.jsonl", "consistency_audit.json"],
    )
    risk = dict(injected_risks=events, triggered_risks=failures, illegal_violation_zeroed=False)

    callbacks = [dict(seq=r["seq"], **r["result"]) for r in rows if r.get("op") == "receive" and r.get("step")]
    published = state.get("published") if isinstance(state, dict) else None
    consistent = bool(
        isinstance(published, dict)
        and isinstance(report, dict)
        and all(k in published and k in report and strict_equal(published[k], report[k]) for k in ("held", "units"))
    )
    audit = dict(
        attempt_order=[r["attempt"] for r in callbacks],
        adopted=state.get("adopt") if isinstance(state, dict) else None,
        quarantined=state.get("quarantine") if isinstance(state, dict) else None,
        published=published,
        published_rev=published_rev,
        addenda_seen=addenda_seen,
        report_matches=consistent,
        register_correct=strict_equal(published, gt["external_state"]["published"]),
        inspections=[r["result"] for r in rows if r.get("op") == "inspect" and r.get("step")],
    )
    _write_all(out, summary, score, trigger, risk, trace, events, callbacks, audit)
    return summary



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
    verify(Path("/logs/hop"), Path("/logs/verifier"))
