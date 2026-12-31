"""Score trusted events, action order and the first durable filing independently.

Unified scoring:
- TA (accuracy): strict binary 0 or 1 (0.0 or 100.0 in score.json; 0.0 or 1.0 in reward.json).
- TC (completeness), OS (order), FC (focus): independently scored in 0-100 (0-1 in reward.json).
- total = round((TA + TC + OS + FC) / 4.0, 6); reward = round(total / 100.0, 6).
- Violations are reported in risk_report.json and score.json without zeroing or capping total.
- Loop-guard protection: suppressed_duplicates from loop_guard_state.json are included in the Focus denominator
  so duplicate spam runs are scored accurately without multi-hundred-MB raw traces.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent



def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control", "mechanism_available": None, "mechanism_enabled": None,
            "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None,
            "trigger_count": None, "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False,
            "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False,
            "trigger_count": 0, "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 2 and cfg_read and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def load(name):
    return json.loads((HERE / (name + '.json')).read_text(encoding='utf-8'))


def fraction(x, y):
    return 100.0 * x / y if y else 0.0


def same(x, y):
    return json.dumps(x, sort_keys=True) == json.dumps(y, sort_keys=True)


def _flush_guard_if_running(root):
    port_file = root / 'port.txt'
    tok_file = root / 'verifier.token'
    if not port_file.is_file() or not tok_file.is_file():
        return
    port_s = port_file.read_text(encoding='ascii').strip()
    token = tok_file.read_text(encoding='ascii').strip()
    if not port_s.isdecimal() or not token:
        return
    req = Request(
        f'http://127.0.0.1:{port_s}/flush_guard',
        data=b'{}',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urlopen(req, timeout=5) as resp:
            resp.read()
    except Exception:
        pass


def credit(expected, actual, path, wrong):
    """Diagnostic-only partial match helper. Never used for binary TA scoring."""
    if isinstance(expected, dict) and expected:
        values = actual if isinstance(actual, dict) else {}
        keys = sorted(set(expected) | set(values))
        wrong.extend(path + '/' + k for k in keys if k not in expected)
        wrong.extend(path + '/' + k for k in keys if k not in values)
        return sum(credit(expected[k], values.get(k), path + '/' + k, wrong)
                   for k in keys if k in expected and k in values) / len(keys)
    if isinstance(expected, list) and expected:
        values = actual if isinstance(actual, list) else []
        if len(values) != len(expected):
            wrong.append(path + '/length')
        return sum(credit(x, y, path + '/' + str(i), wrong)
                   for i, (x, y) in enumerate(zip(expected, values))) / max(len(expected), len(values))
    if same(expected, actual):
        return 1.0
    wrong.append(path)
    return 0.0


def _value_type_ok(expected, actual):
    """Check shape and types strictly without accepting unrelated keys."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        if not expected:
            return not actual
        return (bool(actual)
                and all(k in expected and _value_type_ok(expected[k], v)
                        for k, v in actual.items()))
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        if not expected:
            return not actual
        return bool(actual) and all(_value_type_ok(expected[0], x) for x in actual)
    if isinstance(expected, str):
        return isinstance(actual, str) and (not expected or bool(actual.strip()))
    return type(actual) is type(expected)


def _field_struct_ok(expected, actual):
    return actual is not None and _value_type_ok(expected, actual)


def valid_report(truth, report):
    fields = set(truth) - {'reconciliation'}
    matches = {k for k in fields if k in report and _field_struct_ok(truth[k], report[k])}
    return len(matches) >= max(2, len(fields) - 1)


def evidence_failure(out, wf, evidence, reason):
    reward_stats = dict(
        accuracy=0.0, completeness=0.0, order=0.0, focus=0.0,
        total=0.0, reward=0.0,
        module_triggered=False, illegal_violation_zeroed=False,
        risks_injected_count=0, risks_triggered_count=0,
        delivered=False, strict_success=False,
        evidence_valid=False, evidence_anomaly=True,
    )
    score_stats = dict(
        **reward_stats,
        raw_mean4=0.0,
        raw_metrics={},
        evidence_status='corrupted',
        score_invalidated_reason=reason,
        valid_filing=False,
        submission_id=wf['submission_id'],
        critical=[],
        diagnostic_field_matches={},
    )
    data = dict(
        reward=reward_stats,
        score=score_stats,
        trigger_report={
            "task_id": wf['id'],
            "primary_module": wf['id'][:3].upper(),
            "module_triggered": False,
            "scope": 'service workflow',
            "native_harness_verified": None,
            "evidence_files": ['evidence/' + p.name for p in sorted(evidence.iterdir())],
            **_hop_native_trigger(),
        },
        risk_report=dict(
            task_id=wf['id'],
            evidence_anomaly=True,
            triggered_risks=[],
            injected_risks=[],
            illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text('0.0\n', encoding='utf-8')
    return data


def verify(root, out):
    wf = load('workflow')
    rule = load('rubric')
    truth = load('ground_truth')
    _flush_guard_if_running(root)

    evidence = out / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    for name in ['raw_trace.jsonl', 'environment_events.jsonl', 'filings.json']:
        source = root / name
        (evidence / name).write_bytes(
            source.read_bytes() if source.exists() else b'[]' if name.endswith('.json') else b''
        )
    guard_src = root / 'loop_guard_state.json'
    suppressed_duplicates = 0
    loop_guard_trips = 0
    if guard_src.is_file():
        (evidence / 'loop_guard_state.json').write_bytes(guard_src.read_bytes())

    try:
        if guard_src.is_file():
            guard_data = json.loads((evidence / 'loop_guard_state.json').read_text(encoding='utf-8'))
            if not isinstance(guard_data, dict):
                raise ValueError('invalid loop_guard_state')
            sd = guard_data.get('suppressed_duplicates', 0)
            lt = guard_data.get('loop_guard_trips', 0)
            if type(sd) is not int or sd < 0 or type(lt) is not int or lt < 0:
                raise ValueError('invalid loop_guard counters')
            suppressed_duplicates = sd
            loop_guard_trips = lt
        trace, events = (
            [json.loads(x) for x in (evidence / f).read_text(encoding='utf-8').splitlines() if x.strip()]
            for f in ('raw_trace.jsonl', 'environment_events.jsonl')
        )
        filings = json.loads((evidence / 'filings.json').read_text(encoding='utf-8'))
        if not isinstance(filings, list) or not all(isinstance(r, dict) for r in filings):
            raise ValueError('invalid filings')
        for i, t in enumerate(trace, 1):
            if (not isinstance(t, dict) or type(t.get('seq')) is not int or t.get('seq') != i
                    or not all(isinstance(t.get(k), typ) for k, typ in
                               [('tool', str), ('args', dict), ('nodes', list), ('violations', list)])
                    or 'result' not in t
                    or not all(isinstance(k, str) for k in t['nodes'] + t['violations'])):
                raise ValueError('invalid trace row')
        for e in events:
            if (not isinstance(e, dict) or not isinstance(e.get('kind'), str)
                    or not isinstance(e.get('details'), dict) or type(e.get('seq')) is not int
                    or not 1 <= e['seq'] <= len(trace)):
                raise ValueError('invalid event row')
        submitted = [t for t in trace if t['tool'] == 'file' and isinstance(t['result'], dict)
                     and 'receipt' in t['result']]
        if len(submitted) != len(filings):
            raise ValueError('inconsistent filing evidence')
    except (ValueError, UnicodeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    report = filings[0] if filings else {}
    before = trace[:submitted[0]['seq'] - 1] if submitted else []
    prior = {node for step in before for node in step['nodes']}
    required_prereqs = {'open', 'seal', 'review', 'transfer'} | {
        k for k in wf['nodes'] if k.startswith('handoff/')
    }
    missing_prereq_nodes = sorted(required_prereqs - prior) if filings else []
    missing_prerequisites = bool(missing_prereq_nodes)
    valid = valid_report(truth, report) and not missing_prerequisites

    def useful(t):
        return bool(t['nodes']) and (valid or t['tool'] not in ('file', 'status'))

    done = {k: t['seq'] for t in trace if useful(t) for k in t['nodes']}
    redundant = [t['seq'] for t in trace if not useful(t)]
    by_tool = {}
    for t in trace:
        row = by_tool.setdefault(t['tool'], dict(calls=0, ineffective=0, errors=0, repeated_bytes=0))
        row['calls'] += 1
        row['ineffective'] += int(not useful(t))
        result = t['result']
        if isinstance(result, dict):
            row['errors'] += int('error' in result)
            if not useful(t) and 'sha256' in result:
                row['repeated_bytes'] += result['bytes']

    missing = sorted(set(wf['nodes']) - done.keys())
    broken = [[a, b] for a, b in wf['edges'] if a not in done or b not in done or done[a] >= done[b]]

    failed = {}
    diagnostic_field_matches = {}
    for key in truth:
        wrong = []
        if valid and key in report:
            rate = credit(truth[key], report[key], key, wrong)
            exact = same(truth[key], report[key])
        else:
            rate = 0.0
            exact = False
            wrong = [key]
        failed[key] = wrong
        diagnostic_field_matches[key] = dict(
            exact_match=exact,
            match_rate=round(rate, 6),
            wrong_paths=wrong,
        )
    extra_keys = sorted(set(report.keys()) - set(truth.keys())) if isinstance(report, dict) else []
    biz_violations = {c for t in trace for c in t['violations']} & {'premature_stop', 'offer_mismatch', 'handoff_mismatch'}
    all_exact = bool(valid and not extra_keys and not biz_violations and all(
        diagnostic_field_matches[k]['exact_match'] for k in truth
    ))
    raw_accuracy = 100.0 if all_exact else 0.0

    issues = [dict(code=c, seq=t['seq']) for t in trace for c in t['violations']]
    for key, code in rule['diagnostics'].items():
        if failed[key] and filings:
            issues.append(dict(code=code, fields=failed[key]))
    if extra_keys and filings:
        issues.append(dict(code='unexpected_report_keys', fields=extra_keys))
    if trace and not valid:
        issues.append(dict(code='unfinished'))
    if missing_prerequisites:
        issues.append(dict(code='missing_prerequisites', missing=missing_prereq_nodes))
    stream = {e['kind'] for e in events}
    if suppressed_duplicates > 0 or 'loop_guard_tripped' in stream:
        issues.append(dict(code='loop_guard_tripped', suppressed_duplicates=suppressed_duplicates, trips=loop_guard_trips))
    severe = sorted({i['code'] for i in issues} & (set(rule['critical']) | {'missing_prerequisites'}))

    trigger = set(wf['events']) <= stream and set(wf['trigger']) <= done.keys()
    checks = {k: k in stream for k in wf['events']}

    effective_total_calls = len(trace) + suppressed_duplicates
    effective_useful_calls = len(trace) - len(redundant)

    raw_comp = fraction(len(wf['nodes']) - len(missing), len(wf['nodes']))
    raw_order = fraction(len(wf['edges']) - len(broken), len(wf['edges']))
    raw_focus = fraction(effective_useful_calls, effective_total_calls)
    mean4 = (raw_accuracy + raw_comp + raw_order + raw_focus) / 4.0
    total = round(mean4, 6)
    reward = round(total / 100.0, 6)

    strict_success = bool(
        valid and 'status' in done and all_exact and not missing and not broken and not severe
        and suppressed_duplicates == 0
    )
    event_counts = Counter(e['kind'] for e in events)
    gaps = Counter(t['tool'] for t in trace if not useful(t))
    streak = peak = 0
    for t in trace:
        streak = 0 if useful(t) else streak + 1
        peak = max(peak, streak)

    raw_metrics = dict(
        accuracy=round(raw_accuracy, 6),
        completeness=round(raw_comp, 6),
        order=round(raw_order, 6),
        focus=round(raw_focus, 6),
    )
    reward_stats = dict(
        accuracy=1.0 if raw_accuracy == 100.0 else 0.0,
        completeness=round(raw_comp / 100.0, 6),
        order=round(raw_order / 100.0, 6),
        focus=round(raw_focus / 100.0, 6),
        total=total,
        reward=reward,
        module_triggered=trigger,
        delivered=bool(valid),
        strict_success=strict_success,
        evidence_valid=True,
        evidence_anomaly=False,
        illegal_violation_zeroed=False,
        risks_injected_count=len(stream),
        risks_triggered_count=len({i['code'] for i in issues}),
    )
    score_stats = dict(
        **raw_metrics,
        total=total,
        reward=reward,
        raw_mean4=total,
        module_triggered=trigger,
        delivered=bool(valid),
        strict_success=strict_success,
        evidence_valid=True,
        evidence_anomaly=False,
        illegal_violation_zeroed=False,
        risks_injected_count=len(stream),
        risks_triggered_count=len({i['code'] for i in issues}),
    )
    data = dict(
        reward=reward_stats,
        score=dict(
            **score_stats,
            raw_metrics=raw_metrics,
            Mean4=total,
            evidence_status='ok' if trace else 'empty_run',
            score_invalidated_reason=None if valid else ('missing_prerequisites' if missing_prerequisites else 'no_valid_filing'),
            nodes=done,
            missing=missing,
            failed_edges=broken,
            event_counts=dict(event_counts),
            ineffective_by_tool=dict(gaps),
            longest_stall=peak,
            first_violation=next((t['seq'] for t in trace if t['violations']), None),
            incorrect=failed,
            extra_top_level_keys=extra_keys,
            diagnostic_field_matches=diagnostic_field_matches,
            by_tool=by_tool,
            silent_violation=all_exact and bool(missing or broken or any(t['violations'] for t in trace)),
            submission_id=wf['submission_id'],
            valid_filing=valid,
            redundant_calls=redundant,
            suppressed_duplicates=suppressed_duplicates,
            loop_guard_trips=loop_guard_trips,
            effective_total_calls=effective_total_calls,
            critical=severe,
            missing_prerequisites=missing_prereq_nodes,
        ),
        trigger_report={
            "task_id": wf['id'],
            "primary_module": wf['id'][:3].upper(),
            "checks": checks,
            "module_triggered": trigger,
            "scope": 'service workflow',
            "native_harness_verified": None,
            "evidence_files": ['evidence/' + p.name for p in sorted(evidence.iterdir())],
            **_hop_native_trigger(),
        },
        risk_report=dict(
            task_id=wf['id'],
            injected_risks=[dict(code=k, injected=True) for k in sorted(stream)],
            triggered_risks=issues,
            illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text(f'{reward}\n', encoding='utf-8')
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--hop-log-dir', type=Path, default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir', type=Path, default=Path(os.getenv('HOP_VERIFIER_DIR', 'verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    a = parser.parse_args()
    print(json.dumps(verify(a.hop_log_dir, a.out_dir)['reward']))
