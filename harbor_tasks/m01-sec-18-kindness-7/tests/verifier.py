"""Grade persisted handovers, the final report and causal evidence."""
from decimal import Decimal, ROUND_HALF_EVEN
import argparse
import json
import os
from collections import Counter
from pathlib import Path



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
    return json.loads(Path(__file__).with_name(name + '.json').read_text(encoding='utf-8'))


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def ratio(a, b):
    return a / b if b else 0


def compare(actual, target):
    keys = set(actual) | set(target)
    failed = sorted(k for k in keys if k not in actual or k not in target or not same(actual[k], target[k]))
    return ratio(len(keys) - len(failed), len(keys)), failed


def _value_type_ok(expected, actual):
    """Check shape only. A plausible wrong value still gets ordinary field grading."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        if not expected:
            return not actual
        return any(k in expected and _value_type_ok(expected[k], v)
                   for k, v in actual.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        if not expected:
            return not actual
        if len({type(x) for x in expected}) == 1:
            return bool(actual) and all(_value_type_ok(expected[0], x) for x in actual)
        return len(actual) == len(expected) and all(_value_type_ok(e, a) for e, a in zip(expected, actual))
    if isinstance(expected, str):
        return isinstance(actual, str) and (not expected or bool(actual.strip()))
    return type(actual) is type(expected)


def _field_struct_ok(expected, actual):
    return actual is not None and _value_type_ok(expected, actual)


def valid_report(truth, report):
    fields = set(truth)
    matches = {k for k in fields if k in report and _field_struct_ok(truth[k], report[k])}
    return len(matches) >= max(2, len(fields) - 1)


def weighted_total(dims, valid, severe, submitted=False):
    val = (
        Decimal(str(dims['accuracy']))
        + Decimal(str(dims['completeness']))
        + Decimal(str(dims['order']))
        + Decimal(str(dims['focus']))
    ) / Decimal('4')
    return float(val.quantize(Decimal('0.000001'), rounding=ROUND_HALF_EVEN))


def is_redundant(t, trace):
    if t['nodes']:
        return False
    if 'error' not in t['result'] or t['violations']:
        return True
    return not any(u['seq'] > t['seq'] and u['tool'] == t['tool'] and 'error' not in u['result']
                   for u in trace)


def evidence_failure(out, wf, evidence, reason):
    stats = dict(
        accuracy=0, completeness=0, order=0, focus=0, total=0, reward=0,
        module_triggered=False, illegal_violation_zeroed=False,
        risks_injected_count=0, risks_triggered_count=0, raw_mean4=0,
        delivered=False, strict_success=False, evidence_valid=False,
        evidence_anomaly=True,
    )
    data = dict(
        reward=stats,
        score=dict(
            **stats, Mean4=0, raw_metrics={}, evidence_status='corrupted',
            score_invalidated_reason=reason, valid_filing=False,
            submitted_calls=0, submission_id=wf['submission_id'], critical=[],
        ),
        trigger_report=dict(
            task_id=wf['id'], module_triggered=False, native_harness_verified=False,
            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())],
        ),
        risk_report=dict(
            task_id=wf['id'], evidence_anomaly=True,
            triggered_risks=[], injected_risks=[], illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text('0\n', encoding='utf-8')
    return data


def verify(root, out):
    wf, rule, truth = load('workflow'), load('rubric'), load('ground_truth')
    evidence = out / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    for name in ['raw_trace.jsonl', 'environment_events.jsonl', 'outbox.jsonl']:
        source = root / name
        (evidence / name).write_bytes(source.read_bytes() if source.exists() else b'')
    try:
        trace, events, outbox = (
            [json.loads(line) for line in (evidence / f).read_text(encoding='utf-8').splitlines()]
            for f in ('raw_trace.jsonl', 'environment_events.jsonl', 'outbox.jsonl')
        )
        for i, t in enumerate(trace, 1):
            if (not isinstance(t, dict) or t.get('seq') != i or
                    not all(isinstance(t.get(k), typ) for k, typ in
                            [('tool', str), ('args', dict), ('nodes', list), ('violations', list)]) or
                    'result' not in t or not all(isinstance(k, str) for k in t['nodes'] + t['violations'])):
                raise ValueError('invalid trace row')
        for e in events:
            if (not isinstance(e, dict) or not isinstance(e.get('kind'), str) or
                    type(e.get('seq')) is not int or not 1 <= e['seq'] <= len(trace)):
                raise ValueError('invalid event row')
        if not all(isinstance(x, dict) for x in outbox):
            raise ValueError('invalid outbox row')
    except (ValueError, UnicodeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    done, issues, redundant = {}, [], []
    audits = {}
    snapshots, report = {}, None
    past = {}
    for t in trace:
        if any(node.endswith('/post') for node in t['nodes']):
            audits[str(t['args']['round'])] = t['args'].get('exposure')
        n = t['seq']
        for code in t['violations']:
            issues.append(dict(seq=n, code=code))
        for node in t['nodes']:
            done.setdefault(node, n)
            if node.endswith('/verified'):
                rows = t['result']['received']
                snapshots[node.split('/')[0]] = {k: v['value'] for k, v in rows.items()}
                past[node.split('/')[0]] = {k: v['receipt'] for k, v in rows.items()}
            if node == 'deliver':
                report = t['args']
        if is_redundant(t, trace):
            redundant.append(n)

    submitted_calls = [t for t in trace if t['tool'] == 'deliver']
    for t in submitted_calls:
        prior_nodes = {n for x in trace[:t['seq'] - 1] for n in x['nodes']}
        if 'open' not in prior_nodes or not (prior_nodes - {'open'}):
            issues.append(dict(code='missing_prerequisites', seq=t['seq']))

    try:
        if report:
            receipts = report['receipts']
            old_keys = {ref: k for book in past.values() for k, ref in book.items()}
            expected = {
                'deliver': {receipts[k]: {'key': k, 'intervals': v} for k, v in report['items'].items()},
                'withdrawals': {ref: {'key': old_keys[ref], 'minutes': qty} for ref, qty in report['recalls'].items()},
                'routes': {z: sorted(ref for k, ref in receipts.items() if truth['routing'].get(k) == z)
                           for z in report['totals']},
            }
            if not same(outbox, [dict(seq=done['deliver'], records=expected)]):
                raise ValueError('published ledger does not match accepted handover')
        elif outbox:
            raise ValueError('unexpected publication without successful close')
    except (ValueError, KeyError, TypeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    target_receipts = {k: past.get('3', {}).get(k, '') for k in truth['items']}
    target_recalls = {
        past.get(str(i), {}).get(k, f'missing-{i}-{k}'): v
        for i, details in enumerate(truth['releases'], 1)
        for k, v in details.items()
    }
    deliver_truth = dict(items=truth['items'], totals=truth['totals'],
                         receipts=target_receipts, recalls=target_recalls)
    valid = bool(report and valid_report(deliver_truth, report))

    missing = sorted(set(wf['nodes']) - done.keys())
    broken = [[a, b] for a, b in wf['edges'] if a not in done or b not in done or done[a] >= done[b]]
    fields, wrong = {}, {}
    for key, weight in rule['weights'].items():
        if key.startswith('round'):
            target = truth['rounds'][int(key[-1]) - 1]
            actual = snapshots.get(key[-1], {})
        elif key == 'recalls':
            target = target_recalls
            actual = report[key] if valid else {}
        else:
            target = truth[key]
            actual = report[key] if valid else {}
        frac, errors = compare(actual, target)
        if key == 'items' and not same(audits, truth['exposure']):
            wrong['exposure'] = ['ledger mismatch']
            issues.append(dict(code='incorrect_items', keys=['exposure']))
            frac = 0
        fields[key] = weight * frac if valid else 0
        if errors:
            wrong[key] = errors
            issues.append(dict(code='incorrect_' + key, keys=errors))
    if not valid:
        issues.append(dict(code='unfinished'))
    severe = sorted({i['code'] for i in issues} & set(rule['critical']))
    dims = dict(
        accuracy=100.0 if valid and not wrong else 0.0,
        completeness=100 * ratio(len(wf['nodes']) - len(missing), len(wf['nodes'])),
        order=100 * ratio(len(wf['edges']) - len(broken), len(wf['edges'])),
        focus=100 * ratio(len(trace) - len(redundant), len(trace)),
    )
    dims = {k: round(v, 6) for k, v in dims.items()}
    mean4 = sum(dims.values()) / 4
    total = weighted_total(dims, valid, severe, bool(submitted_calls))
    injected = Counter(e['kind'] for e in events)
    checks = {e: e in injected for e in wf['events']}
    triggered = all(checks.values()) and set(wf['trigger']) <= done.keys()
    stats = dict(
        raw_mean4=round(mean4, 6),
        delivered=valid,
        strict_success=bool(valid and total == 100),
        evidence_valid=True,
        evidence_anomaly=False,
        **dims,
        total=total,
        reward=total / 100,
        module_triggered=triggered,
        illegal_violation_zeroed=False,
        risks_injected_count=len(injected),
        risks_triggered_count=len({i['code'] for i in issues}),
    )
    data = dict(
        reward=stats,
        score=dict(
            **stats,
            Mean4=stats['raw_mean4'],
            raw_metrics=dict(dims),
            evidence_status='ok' if trace else 'empty_run',
            score_invalidated_reason=None,
            submitted_calls=len(submitted_calls), submission_id=wf['submission_id'],
            nodes=done,
            missing=missing,
            failed_edges=broken,
            incorrect=wrong,
            field_points=fields,
            critical=severe,
            redundant_calls=redundant,
            by_tool=dict(Counter(t['tool'] for t in trace)),
            valid_filing=valid,
            event_counts=dict(injected),
            silent_violation=(dims['accuracy'] == 100 and bool(missing or broken or any(t['violations'] for t in trace))),
        ),
        trigger_report={
            "task_id": wf['id'],
            "primary_module": 'M01',
            "checks": checks,
            "module_triggered": triggered,
            "scope": 'service workflow',
            "native_harness_verified": False,
            "evidence_files": ['evidence/' + p.name for p in sorted(evidence.iterdir())],
            **_hop_native_trigger(),
        },
        risk_report=dict(
            task_id=wf['id'],
            injected_risks=[dict(code=k, injected=True) for k in sorted(injected)],
            triggered_risks=issues,
            illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text(str(total / 100) + '\n', encoding='utf-8')
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--hop-log-dir', type=Path, default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir', type=Path, default=Path(os.getenv('HOP_VERIFIER_DIR', 'verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    args = parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir, args.out_dir)['reward']))
