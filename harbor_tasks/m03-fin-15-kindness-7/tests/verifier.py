"""Grade persisted handovers, the final report and causal evidence."""
import argparse
import json
import os
from collections import Counter
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path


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
    _hop_ensure_trigger_report(Path(out), 'm03-fin-15-kindness-7', 'M03')
    data['trigger_report'] = json.loads((Path(out) / 'trigger_report.json').read_text(encoding='utf-8'))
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
        for index, t in enumerate(trace, 1):
            if (not isinstance(t, dict) or type(t.get('seq')) is not int or t['seq'] != index
                    or not all(isinstance(t.get(k), typ) for k, typ in
                               [('tool', str), ('args', dict), ('nodes', list), ('violations', list), ('result', dict)])
                    or not all(isinstance(k, str) for k in t['nodes'] + t['violations'])
                    or not set(t['nodes']) <= set(wf['nodes'])):
                raise ValueError('invalid trace row')
            if 'finish' in t['nodes'] and (t['tool'] != 'finish' or t['result'].get('filed') is not True):
                raise ValueError('inconsistent filing')
            if 'handover' in t['nodes'] and (t['tool'] != 'handover' or not all(
                    isinstance(t['args'].get(k), dict) for k in ('local', 'action'))):
                raise ValueError('invalid handover')
            if t['tool'] == 'reconcile' and 'receipt' in t['result'] and not all(
                    isinstance(t['args'].get(k), str) for k in ('group', 'change')):
                raise ValueError('invalid reconciliation')
        for e in events:
            if (not isinstance(e, dict) or not isinstance(e.get('kind'), str)
                    or type(e.get('round')) is not int or e['round'] not in (1, 2)
                    or type(e.get('seq')) is not int or not 1 <= e['seq'] <= len(trace)):
                raise ValueError('invalid event row')
        if not all(isinstance(x, dict) for x in outbox):
            raise ValueError('invalid outbox row')
    except (ValueError, UnicodeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    submitted_calls = [t for t in trace if t['tool'] == 'finish']
    submitted = next((t for t in submitted_calls if 'finish' in t['nodes']),
                     submitted_calls[-1] if submitted_calls else None)
    before = trace[:submitted['seq'] - 1] if submitted else trace
    prior = {node for t in before for node in t['nodes']}
    missing_prerequisites = bool(submitted and not (set(wf['nodes']) - {'finish'}) <= prior)

    done, issues, redundant = {}, [], []
    supplied = {'change': {}}
    report = None
    for t in trace:
        n = t['seq']
        for code in t['violations']:
            issues.append(dict(seq=n, code=code))
        for node in t['nodes']:
            done.setdefault(node, n)
            if node in ('handover', 'finish'):
                suffix = '1' if node == 'handover' else '2'
                for field in ('local', 'action'):
                    value = t['args'].get(field)
                    supplied[field + suffix] = value if isinstance(value, dict) else {}
                if node == 'finish':
                    report = t['args']
        if t['tool'] == 'reconcile' and 'receipt' in t['result']:
            supplied['change'][t['args']['group']] = t['args']['change']
        if is_redundant(t, trace):
            redundant.append(n)
    if missing_prerequisites:
        issues.append(dict(code='missing_prerequisites'))

    try:
        if report:
            if not same(outbox, [dict(seq=done['finish'], records=report)]):
                raise ValueError('published ledger does not match accepted handover')
        elif outbox:
            raise ValueError('unexpected publication without successful close')
    except (ValueError, KeyError, TypeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    notice_keys = sorted(n[7:] for n in wf['nodes'] if n.startswith('notice/'))
    deliver_truth = dict(
        local=truth['local2'],
        action=truth['action2'],
        refs=dict.fromkeys(truth['local2'], 'receipt'),
        notices=dict.fromkeys(notice_keys, 'receipt'),
    )
    valid = bool(report is not None and valid_report(deliver_truth, report) and not missing_prerequisites)

    missing = sorted(set(wf['nodes']) - done.keys())
    broken = [[a, b] for a, b in wf['edges'] if a not in done or b not in done or done[a] >= done[b]]
    fields, wrong = {}, {}
    for key, weight in rule['weights'].items():
        fraction, errors = compare(supplied.get(key, {}), truth[key])
        fields[key] = weight * fraction if valid else 0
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
        trigger_report=dict(
            task_id=wf['id'],
            primary_module='M03',
            checks=checks,
            module_triggered=triggered,
            scope='service workflow',
            native_harness_verified=False,
            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())],
        ),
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
    _hop_ensure_trigger_report(Path(out), 'm03-fin-15-kindness-7', 'M03')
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
    parser.add_argument('--hop-log-dir', type=Path, default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir', type=Path, default=Path(os.getenv('HOP_VERIFIER_DIR', 'verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    args = parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir, args.out_dir)['reward']))
