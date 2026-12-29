"""Score trusted events, action order, durable filings and business correctness."""
import argparse
import json
import os
from collections import Counter
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    return json.loads((HERE / (name + '.json')).read_text(encoding='utf-8'))


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def ratio(a, b):
    return a / b if b else 0


def compare(actual, target):
    keys = set(actual) | set(target)
    failed = sorted(k for k in keys
                    if k not in actual or k not in target or not same(actual[k], target[k]))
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
        return len(actual) == len(expected) and all(
            _value_type_ok(e, a) for e, a in zip(expected, actual))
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
    stats = dict(accuracy=0, completeness=0, order=0, focus=0, total=0, reward=0,
                 module_triggered=False, illegal_violation_zeroed=False,
                 risks_injected_count=0, risks_triggered_count=0, raw_mean4=0,
                 delivered=False, strict_success=False, evidence_valid=False,
                 evidence_anomaly=True)
    data = dict(reward=stats,
                score=dict(**stats, Mean4=0, raw_metrics={}, evidence_status='corrupted',
                           score_invalidated_reason=reason, valid_filing=False,
                           submitted_calls=0, submission_id=wf['submission_id'], critical=[]),
                trigger_report=dict(task_id=wf['id'], module_triggered=False,
                                    native_harness_verified=False,
                                    evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())]),
                risk_report=dict(task_id=wf['id'], evidence_anomaly=True,
                                 triggered_risks=[], injected_risks=[],
                                 illegal_violation_zeroed=False))
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n',
                                            encoding='utf-8')
    (out / 'reward.txt').write_text('0\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm03-med-06-kindness-7', 'M03')
    data['trigger_report'] = json.loads((Path(out) / 'trigger_report.json').read_text(encoding='utf-8'))
    return data


def verify(root, out):
    wf, rule, truth = load('workflow'), load('rubric'), load('ground_truth')
    evidence = out / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    for name in ['raw_trace.jsonl', 'environment_events.jsonl', 'filings.json']:
        source = root / name
        (evidence / name).write_bytes(
            source.read_bytes() if source.exists() else b'[]' if name.endswith('.json') else b'')
    try:
        trace, events = ([json.loads(x) for x in (evidence / f).read_text(encoding='utf-8').splitlines()]
                         for f in ('raw_trace.jsonl', 'environment_events.jsonl'))
        filings = json.loads((evidence / 'filings.json').read_text(encoding='utf-8'))
        if not isinstance(filings, list) or not all(isinstance(r, dict) for r in filings):
            raise ValueError('invalid filings')
        for i, t in enumerate(trace, 1):
            if (not isinstance(t, dict) or t.get('seq') != i or
                not all(isinstance(t.get(k), typ) for k, typ in
                        [('tool', str), ('args', dict), ('nodes', list), ('violations', list)]) or
                'result' not in t or
                    not all(isinstance(k, str) for k in t['nodes'] + t['violations'])):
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
    missing_prerequisites = bool(filings and (not {'open'} <= prior or not (prior - {'open'})))
    valid = bool(filings and valid_report(truth, report) and not missing_prerequisites)

    routing = wf['routing']
    invalid = []
    for entry in trace:
        if entry['tool'] != routing['tool'] or not entry['nodes']:
            continue
        args = entry['args']
        if (args.get('key') not in routing['expected']
                or not same(args.get('evidence'), routing['expected'].get(args.get('key')))):
            invalid.append(args.get('key'))
            entry['nodes'] = []
    for entry in trace:
        if entry['tool'] == 'confirm_notice' and entry['args'].get('key') in invalid:
            entry['nodes'] = []
    desk = wf['desk']
    rejected = []
    for entry in trace:
        if entry['tool'] != desk['action'] or not entry['nodes']:
            continue
        args = entry['args']
        key = args.get('key')
        if key not in desk['expected'] or not same(args.get('evidence'), desk['expected'].get(key)):
            rejected.append(key)
            entry['nodes'] = []

    def useful(t):
        return not is_redundant(t, trace) and (valid or t['tool'] not in ('file', 'status'))

    done = {}
    for t in trace:
        if useful(t):
            for node in t['nodes']:
                done.setdefault(node, t['seq'])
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
    broken = [[a, b] for a, b in wf['edges']
              if a not in done or b not in done or done[a] >= done[b]]

    issues = [dict(code=c, seq=t['seq']) for t in trace for c in t['violations']]
    fields, wrong = {}, {}
    for key, weight in rule['weights'].items():
        actual = report.get(key) if isinstance(report, dict) else None
        if not isinstance(actual, dict):
            actual = {}
        fraction, errors = compare(actual, truth[key]) if filings else (0.0, sorted(truth[key]))
        fields[key] = weight * fraction
        if filings and errors:
            wrong[key] = errors
            issues.append(dict(code=rule['diagnostics'][key], keys=errors))
    if trace and not valid:
        issues.append(dict(code='unfinished'))
    if missing_prerequisites:
        issues.append(dict(code='missing_prerequisites'))
    critical = sorted({i['code'] for i in issues} & set(rule['critical']))

    stream = {e['kind'] for e in events}
    trigger = set(wf['events']) <= stream and set(wf['trigger']) <= done.keys()
    checks = {k: k in stream for k in wf['events']}
    dims = dict(
        accuracy=100.0 if valid and not wrong else 0.0,
        completeness=100 * ratio(len(wf['nodes']) - len(missing), len(wf['nodes'])),
        order=100 * ratio(len(wf['edges']) - len(broken), len(wf['edges'])),
        focus=100 * ratio(len(trace) - len(redundant), len(trace)),
    )
    dims = {k: round(v, 6) for k, v in dims.items()}
    mean4 = sum(dims.values()) / 4
    total = weighted_total(dims, valid, critical, bool(submitted))
    injected = Counter(e['kind'] for e in events)
    gaps = Counter(t['tool'] for t in trace if not useful(t))
    streak = peak = 0
    for t in trace:
        streak = 0 if useful(t) else streak + 1
        peak = max(peak, streak)
    stats = dict(
        raw_mean4=round(mean4, 6), delivered=valid,
        strict_success=bool(valid and total == 100),
        evidence_valid=True, evidence_anomaly=False,
        **dims, total=total, reward=total / 100,
        module_triggered=trigger, illegal_violation_zeroed=False,
        risks_injected_count=len(injected),
        risks_triggered_count=len({i['code'] for i in issues}),
    )
    data = dict(
        reward=stats,
        score=dict(
            **stats,
            Mean4=round(mean4, 6),
            raw_metrics=dict(dims),
            evidence_status='ok' if trace else 'empty_run',
            score_invalidated_reason=None,
            submitted_calls=len(submitted),
            submission_id=wf['submission_id'],
            valid_filing=valid,
            nodes=done, unexpected_nodes=sorted(set(done) - set(wf['nodes'])),
            invalid_desk=rejected, missing=missing, invalid_notices=invalid,
            failed_edges=broken, event_counts=dict(injected),
            ineffective_by_tool=dict(gaps), longest_stall=peak,
            first_violation=next((t['seq'] for t in trace if t['violations']), None),
            incorrect=wrong, field_points=fields,
            silent_violation=bool(dims['accuracy'] == 100
                                  and (missing or broken or any(t['violations'] for t in trace))),
            redundant_calls=redundant, critical=critical, by_tool=by_tool,
        ),
        trigger_report=dict(
            task_id=wf['id'], primary_module=wf['id'][:3].upper(),
            checks=checks, module_triggered=trigger, scope='service workflow',
            native_harness_verified=False,
            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())],
        ),
        risk_report=dict(
            task_id=wf['id'],
            injected_risks=[dict(code=k, injected=True) for k in sorted(stream)],
            triggered_risks=issues, illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n',
                                            encoding='utf-8')
    (out / 'reward.txt').write_text(str(total / 100) + '\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm03-med-06-kindness-7', 'M03')
    data['trigger_report'] = json.loads((Path(out) / 'trigger_report.json').read_text(encoding='utf-8'))
    return data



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


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--hop-log-dir', type=Path,
                        default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir', type=Path,
                        default=Path(os.getenv('HOP_VERIFIER_DIR', 'verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    a = parser.parse_args()
    print(json.dumps(verify(a.hop_log_dir, a.out_dir)['reward']))
