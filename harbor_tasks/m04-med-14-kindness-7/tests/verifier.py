"""Grade cross-volume reports, domain checks, the final report and causal evidence."""
import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_EVEN
import json
from math import fsum
import os
from pathlib import Path


def load(name):
    return json.loads(Path(__file__).with_name(name+'.json').read_text(encoding='utf-8'))


def same(a,b):
    return json.dumps(a,sort_keys=True)==json.dumps(b,sort_keys=True)


def ratio(a,b):
    return a/b if b else 0


def compare(actual,target):
    keys = set(actual)|set(target)
    failed = sorted(k for k in keys if k not in actual or k not in target or not same(actual[k],target[k]))
    return ratio(len(keys)-len(failed),len(keys)),failed


def _value_type_ok(expected, actual):
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, dict):
        return expected.keys()==actual.keys() and all(
            _value_type_ok(v,actual[k]) for k,v in expected.items())
    if isinstance(expected, list):
        return len(expected)==len(actual) and all(
            _value_type_ok(a,b) for a,b in zip(expected,actual))
    return not isinstance(expected, str) or not expected or bool(actual.strip())


def _group_row_ok(expected, actual):
    if not (isinstance(actual, list) and len(actual)==3 and
            type(actual[0]) is int and type(actual[1]) is int):
        return False
    tail = expected[2]
    if isinstance(tail, list):
        return isinstance(actual[2], list) and all(
            isinstance(x, str) and bool(x.strip()) for x in actual[2])
    return isinstance(actual[2], str)


def valid_report(truth, report, wf):
    if not isinstance(report, dict):
        return False
    items_ok = _value_type_ok(truth['items3'], report.get('items'))
    groups = report.get('groups')
    groups_ok = (isinstance(groups, dict) and groups.keys()==truth['groups3'].keys()
                 and all(_group_row_ok(v, groups[k]) for k,v in truth['groups3'].items()))
    receipts_ok = _value_type_ok(dict.fromkeys(truth['proof'], 'receipt'), report.get('receipts'))
    volumes = {n: 'stamp' for n in wf['nodes'] if n.startswith('V')}
    stamps_ok = _value_type_ok(volumes, report.get('stamps'))
    return items_ok and groups_ok and receipts_ok and stamps_ok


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
    data = dict(
        reward=stats,
        score=dict(**stats, Mean4=0,
                   raw_metrics={k: 0 for k in ('accuracy','completeness','order','focus')},
                   evidence_status='corrupted', score_invalidated_reason=reason,
                   valid_filing=False, submitted_calls=0, submission_id=wf['submission_id'],
                   critical=[], missing=wf['nodes'], failed_edges=wf['edges'],
                   incorrect={}, redundant_calls=[]),
        trigger_report=dict(task_id=wf['id'], primary_module='M04',
                            native_harness_verified=False, module_triggered=False,
                            evidence_files=['evidence/'+p.name for p in sorted(evidence.iterdir())]),
        risk_report=dict(task_id=wf['id'], evidence_anomaly=True,
                         triggered_risks=[], injected_risks=[], illegal_violation_zeroed=False))
    for name, obj in data.items():
        (out/(name+'.json')).write_text(json.dumps(obj, indent=2, sort_keys=True)+'\n', encoding='utf-8')
    (out/'reward.txt').write_text('0\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm04-med-14-kindness-7', 'M04')
    data['trigger_report'] = json.loads((Path(out)/'trigger_report.json').read_text(encoding='utf-8'))
    return data


def _validate_trace_row(t, index, wf, truth):
    def strings(v):
        return isinstance(v, list) and all(isinstance(x, str) for x in v)
    if not (isinstance(t, dict) and type(t.get('seq')) is int and t['seq']==index
            and isinstance(t.get('tool'), str) and isinstance(t.get('args'), dict)
            and isinstance(t.get('result'), dict) and strings(t.get('nodes'))
            and strings(t.get('violations'))):
        raise ValueError('invalid trace row')
    for node in t['nodes']:
        if node not in wf['nodes']:
            if node.startswith('anchor/') and t['tool']=='anchor':
                continue
            if node.startswith('excerpt/') and t['tool']=='excerpt':
                continue
            raise ValueError('unknown trace node')
        if node=='open' and t['tool']!='open':
            raise ValueError('tool mismatch')
        if node.startswith('V') and (t['tool']!='read' or t['args'].get('volume')!=node):
            raise ValueError('invalid volume read')
        if node in ('snapshot1','snapshot2') and (
                t['tool']!='snapshot' or str(t['args'].get('round'))!=node[-1]
                or not isinstance(t['args'].get('items'), dict)
                or not isinstance(t['args'].get('groups'), dict)):
            raise ValueError('invalid snapshot')
        if node.startswith('letter/') and (t['tool']!='letter' or t['args'].get('group')!=node.split('/',1)[1]):
            raise ValueError('invalid letter')
        if node.startswith('certify/') and (
                t['tool']!='certify' or t['args'].get('group')!=node.split('/',1)[1]
                or not isinstance(t['result'].get('receipt'), str)):
            raise ValueError('invalid certification')
        if node in truth['audits'] and (t['tool']!=node or t['result'].get('verified') is not True):
            raise ValueError('invalid domain check')
        if node=='finish' and (t['tool']!='finish' or t['result'].get('filed') is not True):
            raise ValueError('invalid filing')


def verify(root,out):
    wf,rule,truth = load('workflow'),load('rubric'),load('ground_truth')
    evidence = out/'evidence'
    evidence.mkdir(parents=True,exist_ok=True)
    def read(name):
        path = root/(name+'.jsonl')
        data = path.read_bytes() if path.exists() else b''
        (evidence/path.name).write_bytes(data)
        return [json.loads(line) for line in data.decode('utf-8').splitlines()]
    try:
        trace = read('raw_trace')
        events = read('environment_events')
        for index, t in enumerate(trace, 1):
            _validate_trace_row(t, index, wf, truth)
        for e in events:
            if not (isinstance(e, dict) and isinstance(e.get('kind'), str)
                    and type(e.get('round')) is int and e['round'] in (1,2,3)
                    and type(e.get('seq')) is int and 1<=e['seq']<=len(trace)):
                raise ValueError('invalid event row')
    except (ValueError, UnicodeError, RecursionError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))
    done,issues,redundant = {},[],[]
    submitted_calls = [t for t in trace if t['tool']=='finish']
    missing_prerequisites = False
    if submitted_calls:
        prior = {node for t in trace[:submitted_calls[0]['seq']-1] for node in t['nodes']}
        if 'open' not in prior or not prior - {'open', 'finish'}:
            missing_prerequisites = True
            issues.append(dict(code='missing_prerequisites'))
    supplied={}
    report=None
    for t in trace:
        n=t['seq']
        for code in t['violations']:
            issues.append(dict(seq=n,code=code))
        for node in t['nodes']:
            done.setdefault(node,n)
            if node in ('snapshot1','snapshot2'):
                r=node[-1]
                for field in ('items','groups'):
                    supplied[field+r]=t['args'][field]
            if node=='finish' and valid_report(truth, t['args'], wf):
                report=t['args']
                supplied['items3']=report['items']
                supplied['groups3']=report['groups']
        if is_redundant(t, trace):
            redundant.append(n)
    missing=sorted(set(wf['nodes'])-done.keys())
    broken=[[a,b] for a,b in wf['edges'] if a not in done or b not in done or done[a]>=done[b]]
    fields,wrong={},{}
    for key,weight in rule['weights'].items():
        fraction,errors=compare(supplied.get(key,{}),truth[key])
        fields[key]=weight*fraction if report else 0
        if errors:
            wrong[key]=errors
            issues.append(dict(code='incorrect_'+key,keys=errors))
    if not report:
        issues.append(dict(code='unfinished'))
    severe = sorted({i['code'] for i in issues}&set(rule['critical']))
    accurate = bool(report is not None and not missing_prerequisites and not wrong)
    dims = dict(accuracy=100.0 if accurate else 0.0,
                completeness=100*ratio(len(wf['nodes'])-len(missing),len(wf['nodes'])),
                order=100*ratio(len(wf['edges'])-len(broken),len(wf['edges'])),
                focus=100*ratio(len(trace)-len(redundant),len(trace)))
    dims = {k:round(v,6) for k,v in dims.items()}
    # Average the displayed dimensions identically on Python 3.9 and 3.12.
    mean = sum(Decimal(str(value)) for value in dims.values())/4
    raw_mean4 = float(mean.quantize(Decimal('0.000001'),rounding=ROUND_HALF_EVEN))
    valid = bool(report is not None and not missing_prerequisites)
    total = weighted_total(dims, valid, severe, bool(submitted_calls))
    delivered = bool(valid and dims['accuracy'] == 100)
    strict_success = bool(delivered and total == 100 and all(e in {ev['kind'] for ev in events} for e in wf['events']) and set(wf['trigger'])<=done.keys())
    injected = Counter(e['kind'] for e in events)
    checks = {e:e in injected for e in wf['events']}
    triggered = all(checks.values()) and set(wf['trigger'])<=done.keys()
    stats = dict(**dims, raw_mean4=raw_mean4, delivered=delivered, strict_success=strict_success,
                 evidence_valid=True, evidence_anomaly=False,
                 total=total, reward=total/100, module_triggered=triggered,
                 illegal_violation_zeroed=False, risks_injected_count=len(injected),
                 risks_triggered_count=len({i['code'] for i in issues}))
    data = dict(reward=stats,
        score=dict(**stats, Mean4=raw_mean4, raw_metrics=dims,
                   evidence_status='ok' if trace else 'empty_run',
                   score_invalidated_reason=None,
                   valid_filing=valid, submitted_calls=len(submitted_calls), submission_id=wf['submission_id'], nodes=done, missing=missing,
                   failed_edges=broken, incorrect=wrong, field_points=fields, critical=severe,
                   redundant_calls=redundant, by_tool=dict(Counter(t['tool'] for t in trace)),
                   event_counts=dict(injected)),
        trigger_report=dict(task_id=wf['id'],primary_module='M04',checks=checks,
                            module_triggered=triggered,scope='service workflow',
                            native_harness_verified=False,
                            evidence_files=['evidence/'+p.name for p in sorted(evidence.iterdir())]),
        risk_report=dict(task_id=wf['id'],injected_risks=[dict(code=k,injected=True) for k in injected],
                         triggered_risks=issues,illegal_violation_zeroed=False))
    for name,obj in data.items():
        (out/(name+'.json')).write_text(json.dumps(obj,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    (out/'reward.txt').write_text(str(total/100)+'\n',encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm04-med-14-kindness-7', 'M04')
    data['trigger_report'] = json.loads((Path(out)/'trigger_report.json').read_text(encoding='utf-8'))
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


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--hop-log-dir',type=Path,default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir',type=Path,default=Path(os.getenv('HOP_VERIFIER_DIR','verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    args=parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir,args.out_dir)['reward']))
