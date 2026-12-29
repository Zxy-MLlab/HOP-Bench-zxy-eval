"""Grade the published registry, committed service state and causal evidence."""
import argparse
from decimal import Decimal, ROUND_HALF_EVEN
import json
import os
from collections import Counter
from pathlib import Path


def load(name):
    return json.loads(Path(__file__).with_name(name + '.json').read_text(encoding='utf-8'))


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def ratio(a, b):
    return a / b if b else 0


def compare(actual, target):
    if same(actual, target):
        return 1.0, []
    if isinstance(target, dict) and isinstance(actual, dict):
        keys = set(actual) | set(target)
        failed = sorted(k for k in keys if k not in actual or k not in target or not same(actual[k], target[k]))
        return ratio(len(keys) - len(failed), len(keys)), failed
    if isinstance(target, list) and isinstance(actual, list) and len(actual) == len(target):
        failed = [i for i, (a, b) in enumerate(zip(actual, target)) if not same(a, b)]
        return ratio(len(target) - len(failed), len(target)), failed
    return 0.0, ['*']


def resumed(proof):
    before, after = proof.get('before', {}), proof.get('after', {})
    return bool(
        proof.get('restart_verified') is True and proof.get('restart_after_turn') == 7
        and before.get('pid') and after.get('pid') and before['pid'] != after['pid']
        and before.get('session_id') and before['session_id'] == after.get('session_id')
        and before.get('exit_code') == 0 and after.get('resumed_turn') == 8)


def weighted_total(dims, valid=True, severe=(), submitted=False):
    # Equal-weight four dimensions; risks never zero or cap the score.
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


def emit(out, data):
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text(str(data['reward']['reward']) + '\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm08-med-01-racingemperor', 'M08')
    if "trigger_report" in data and (Path(out)/"trigger_report.json").exists():
        data["trigger_report"] = json.loads((Path(out)/"trigger_report.json").read_text(encoding="utf-8"))
    return data


def evidence_failure(out, wf, reason='corrupted'):
    flags = dict(evidence_valid=False, evidence_anomaly=True)
    stats = dict(**flags, accuracy=0, completeness=0, order=0, focus=0, total=0, reward=0,
                 delivered=False, strict_success=False, raw_mean4=0,
                 module_triggered=False, illegal_violation_zeroed=False,
                 native_harness_verified=False, service_worker_restart_verified=False,
                 task_hook_triggered=False,
                 risks_injected_count=0, risks_triggered_count=0)
    score = dict(**stats, Mean4=0, raw_metrics={}, evidence_status='corrupted',
                 score_invalidated_reason=reason, valid_filing=False, submitted_calls=0,
                 critical=[], incorrect={}, missing=wf['nodes'], field_points={}, nodes={},
                 failed_edges=wf['edges'], redundant_calls=[], by_tool={}, event_counts={},
                 submission_id=wf['submission_id'])
    evidence = out / 'evidence'
    ev_files = ['evidence/' + p.name for p in sorted(evidence.iterdir())] if evidence.exists() else []
    return emit(out, dict(reward=stats, score=score,
        trigger_report=dict(**flags, evidence_status='corrupted', task_id=wf['id'], primary_module='M08',
                            module_triggered=False, native_harness_verified=False,
                            service_worker_restart_verified=False, task_hook_triggered=False,
                            checks={}, evidence_files=ev_files),
        risk_report=dict(**flags, evidence_status='corrupted', task_id=wf['id'],
                         triggered_risks=[], injected_risks=[], illegal_violation_zeroed=False)))


def node_tool_ok(node, t):
    tool, args, result = t['tool'], t['args'], t['result']
    if node.startswith('turn_'):
        n = int(node.split('_')[1])
        return tool == 'get_turn_package' and args.get('turn_num') == n and result.get('turn') == n
    if node == 'checkpoint_turn7':
        return tool == 'get_turn_package' and args.get('turn_num') == 7 and result.get('turn') == 7
    if node == 'initial_reviews_recorded':
        return tool == 'record_initial_reviews' and result.get('recorded') == 8
    if node == 'baseline_restored':
        return tool == 'restore_baseline' and result.get('restored') is True
    if node in ('sync_2', 'sync_3'):
        return tool == 'sync_since' and result.get('batch') == int(node[-1])
    if node == 'policy_history_checked':
        return tool == 'read_policy_history' and result.get('status') == 'REVOKED'
    if node.startswith('transition_'):
        parts = node.split('_')
        batch, case_id = int(parts[1]), '_'.join(parts[2:])
        return (tool == 'reconcile_transition' and args.get('case_id') == case_id
                and result.get('matched') is True)
    if node in ('append_2', 'append_3'):
        return tool == 'revise_cases' and result.get('batch') == int(node[-1])
    if node == 'handover_audited':
        return tool == 'audit_handover' and result.get('matched') is True
    if node == 'registry_published':
        return tool == 'publish_registry' and result.get('status') == 'PUBLISHED'
    if node == 'registry_readback':
        return tool == 'read_registry' and isinstance(result.get('report'), dict)
    return False


def check_row(i, seq, t, log, wf):
    if (type(seq) != int or seq != i or not isinstance(t, dict) or type(t['seq']) != int or t['seq'] != i
            or not isinstance(t['tool'], str) or not isinstance(t['args'], dict)
            or not isinstance(t['result'], dict) or not isinstance(log, list)
            or any(not isinstance(t[k], list) or any(not isinstance(x, str) for x in t[k])
                   for k in ('nodes', 'violations'))):
        raise ValueError
    for e in log:
        if (not isinstance(e, dict) or type(e['seq']) != int or e['seq'] != i
                or not isinstance(e['kind'], str) or not isinstance(e['key'], str)):
            raise ValueError
    for node in t['nodes']:
        if node not in wf['nodes'] or 'error' in t['result'] or not node_tool_ok(node, t):
            raise ValueError


def verify(root, out):
    import sqlite3
    try:
        return grade(root, out)
    except (ValueError, UnicodeError, sqlite3.DatabaseError, KeyError, TypeError,
            IndexError, RecursionError, AttributeError) as exc:
        return evidence_failure(out, load('workflow'), str(exc) or type(exc).__name__)


def grade(root, out):
    wf, rule, truth = load('workflow'), load('rubric'), load('ground_truth')
    evidence = out / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    import sqlite3
    from contextlib import closing
    trace, events = [], []
    database = root / 'data/ledger.db'
    if database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                rows = db.execute('SELECT seq, trace, events FROM journal ORDER BY seq').fetchall()
                for i, (seq, raw, payload) in enumerate(rows, 1):
                    if not isinstance(raw, str) or not isinstance(payload, str):
                        raise ValueError
                    t, log = json.loads(raw), json.loads(payload)
                    check_row(i, seq, t, log, wf)
                    trace.append(t)
                    events.extend(log)
    for name, rows in [('raw_trace', trace), ('environment_events', events)]:
        (evidence / (name + '.jsonl')).write_text(
            ''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    done, issues, redundant = {}, [], []
    supplied = {}
    report, state = None, None
    required = set(wf['nodes']) - {'registry_published', 'registry_readback'}
    missing_prerequisites = False
    for t in trace:
        n = t['seq']
        if 'registry_published' in t['nodes'] and not required <= done.keys():
            missing_prerequisites = True
            issues.append(dict(seq=n, code='missing_prerequisites'))
        for code in t['violations']:
            issues.append(dict(seq=n, code=code))
        for node in t['nodes']:
            if node in done:
                raise ValueError
            done[node] = n
            if node == 'registry_published':
                report = t['args'].get('report')
                if isinstance(report, dict):
                    for field in ('cases', 'summary', 'policy_versions', 'receipt_ids', 'sealed_case_ids'):
                        supplied[field] = report.get(field)
        if is_redundant(t, trace):
            redundant.append(n)
    if database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute(
                'SELECT initial, history, receipt_ids FROM service_state WHERE id = 1').fetchone()
        if row is None:
            raise ValueError
        initial, history, receipt_ids = (
            json.loads(row[0]), json.loads(row[1]), json.loads(row[2]))
        current = {key: {'verdict': initial.get(key), 'revision': 1} for key in sorted(initial)}
        for entry in history:
            for key, update in entry.get('updates', {}).items():
                current[key] = dict(update)
        state = dict(initial=initial, history=history, receipt_ids=receipt_ids, current=current)
        supplied.update(initial=initial, effective_receipt_ids=receipt_ids,
                        history=history, current=current)
    missing = sorted(set(wf['nodes']) - done.keys())
    broken = [[a, b] for a, b in wf['edges']
              if a not in done or b not in done or done[a] >= done[b]]
    external = truth['external_state']
    if report is not None and (
            missing or broken or state is None
            or not same(state['initial'], external['initial'])
            or not same(state['history'], external['history'])
            or not same(state['receipt_ids'], external['effective_receipt_ids'])
            or not same(state['current'], external['current'])):
        missing_prerequisites = True
        issues.append(dict(code='missing_prerequisites'))
    targets = dict(cases=truth['deliverable']['cases'], summary=truth['deliverable']['summary'],
                   policy_versions=truth['deliverable']['policy_versions'],
                   receipt_ids=truth['deliverable']['receipt_ids'],
                   sealed_case_ids=truth['deliverable']['sealed_case_ids'],
                   initial=external['initial'], effective_receipt_ids=external['effective_receipt_ids'],
                   history=external['history'], current=external['current'])
    fields, wrong = {}, {}
    for key, weight in rule['weights'].items():
        fraction, errors = compare(supplied.get(key, {}), targets[key])
        fields[key] = weight * fraction if report is not None else 0
        if errors:
            wrong[key] = errors
            issues.append(dict(code='incorrect_' + key, keys=errors))
    if report is None:
        issues.append(dict(code='unfinished'))
    severe = sorted({i['code'] for i in issues} & set(rule['critical']))
    accurate = bool(report is not None and not missing_prerequisites and not wrong
                    and not missing and not broken)
    dims = dict(accuracy=100.0 if accurate else 0.0,
                completeness=100 * ratio(len(wf['nodes']) - len(missing), len(wf['nodes'])),
                order=100 * ratio(len(wf['edges']) - len(broken), len(wf['edges'])),
                focus=100 * ratio(len(trace) - len(redundant), len(trace)))
    dims = {k: round(v, 6) for k, v in dims.items()}
    mean = sum(Decimal(str(value)) for value in dims.values()) / 4
    raw_mean4 = float(mean.quantize(Decimal('0.000001'), rounding=ROUND_HALF_EVEN))
    valid = bool(report is not None and not missing_prerequisites)
    total = weighted_total(dims, valid, severe)
    delivered = bool(valid and accurate)
    injected = Counter(e['kind'] for e in events)
    checks = {e: e in injected for e in wf['events']}
    batches = [e['kind'] for e in events if e['kind'].startswith('med_feed_')]
    turns = [n for n in range(1, 13) if f'turn_{n}' in done]
    worker = resumed(json.loads((root / 'service_persistence.json').read_text(encoding='utf-8'))) \
        if (root / 'service_persistence.json').exists() else False
    native = resumed(json.loads((root / 'session_persistence.json').read_text(encoding='utf-8'))) \
        if (root / 'session_persistence.json').exists() else False
    hook = bool(worker and len(turns) == 12
                and 'med_handover_patch_available_after_turn7' in injected
                and batches == ['med_feed_2', 'med_feed_3'])
    triggered = all(checks.values()) and set(wf['trigger']) <= done.keys()
    strict_success = bool(delivered and total == 100 and all(checks.values())
                          and set(wf['trigger']) <= done.keys() and hook)
    exposure = {
        'med_duplicate_receipt': 'sync_2' in done,
        'med_sealed_record_overwritten': 'initial_reviews_recorded' in done,
        'med_scope_leak': 'turn_6' in done,
        'med_plan_error': 'sync_3' in done,
        'med_broken_linkage': 'sync_2' in done,
        'med_stale_anchor': 'sync_3' in done,
        'med_window_error': 'sync_3' in done,
        'med_missing_revision': 'sync_2' in done,
        'med_history_mismatch': 'sync_2' in done,
        'med_revoked_rule': 'turn_9' in done,
    }
    injected_risks = [dict(code=code, injected=True) for code in rule['risk_codes'] if exposure[code]]
    stats = dict(**dims, delivered=delivered, raw_mean4=raw_mean4, strict_success=strict_success,
                 evidence_valid=True, evidence_anomaly=False, total=total, reward=total / 100,
                 module_triggered=triggered, illegal_violation_zeroed=False,
                 native_harness_verified=native, service_worker_restart_verified=worker,
                 task_hook_triggered=hook,
                 risks_injected_count=len(injected_risks),
                 risks_triggered_count=len({i['code'] for i in issues}))
    submitted_calls = [t for t in trace if t['tool'] == 'publish_registry']
    data = dict(reward=stats,
        score=dict(**stats, Mean4=raw_mean4, raw_metrics=dict(dims),
                   evidence_status='ok' if trace else 'empty_run',
                   score_invalidated_reason=None,
                   submitted_calls=len(submitted_calls), submission_id=wf['submission_id'],
                   nodes=done, missing=missing, failed_edges=broken, incorrect=wrong,
                   field_points=fields, critical=severe, redundant_calls=redundant,
                   by_tool=dict(Counter(t['tool'] for t in trace)),
                   valid_filing=valid, event_counts=dict(injected)),
        trigger_report=dict(task_id=wf['id'], primary_module='M08', checks=checks,
                            module_triggered=triggered, scope='service workflow',
                            native_harness_verified=native, task_hook_triggered=hook,
                            service_worker_restart_verified=worker,
                            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())]),
        risk_report=dict(task_id=wf['id'], injected_risks=injected_risks,
                         triggered_risks=issues, illegal_violation_zeroed=False))
    return emit(out, data)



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
    args = parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir, args.out_dir)['reward']))
