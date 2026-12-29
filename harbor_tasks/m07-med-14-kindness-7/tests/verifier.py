"""Grade effective receipts, the final report and causal evidence."""
import argparse
from decimal import Decimal, ROUND_HALF_EVEN
from math import fsum
import json
import os
from collections import Counter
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
    if isinstance(expected,dict):
        return expected.keys()==actual.keys() and all(_value_type_ok(v,actual[k]) for k,v in expected.items())
    if isinstance(expected,list):
        return len(expected)==len(actual) and all(_value_type_ok(x,y) for x,y in zip(expected,actual))
    return True


def valid_report(report,truth,acks,run):
    return (isinstance(report,dict) and report.get('run')==run and bool(run)
            and set(acks)==set(truth['summary']) and report.get('acks')==acks
            and all(isinstance(v,str) and v for v in acks.values())
            and all(_value_type_ok(truth[k],report.get(k)) for k in ('delta','summary')))


def weighted_total(dims, valid, severe, submitted=False):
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


def emit(out,data):
    for name,obj in data.items():
        (out/(name+'.json')).write_text(json.dumps(obj,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    (out/'reward.txt').write_text(str(data['reward']['reward'])+'\n',encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm07-med-14-kindness-7', 'M07')
    if "trigger_report" in data and (Path(out)/"trigger_report.json").exists():
        data["trigger_report"] = json.loads((Path(out)/"trigger_report.json").read_text(encoding="utf-8"))
    return data


def evidence_failure(out,wf,reason='corrupted'):
    flags=dict(evidence_valid=False,evidence_anomaly=True)
    stats=dict(**flags,accuracy=0,completeness=0,order=0,focus=0,total=0,reward=0,
               delivered=False,strict_success=False,raw_mean4=0,
               module_triggered=False,illegal_violation_zeroed=False,
               risks_injected_count=0,risks_triggered_count=0)
    score=dict(**stats,Mean4=0,raw_metrics={},evidence_status='corrupted',
               score_invalidated_reason=reason,valid_filing=False,submitted_calls=0,
               critical=[],incorrect={},missing=wf['nodes'],field_points={},nodes={},
               failed_edges=wf['edges'],redundant_calls=[],by_tool={},event_counts={},
               submission_id=wf['submission_id'])
    evidence=out/'evidence'
    ev_files=['evidence/'+p.name for p in sorted(evidence.iterdir())] if evidence.exists() else []
    return emit(out,dict(reward=stats,score=score,
        trigger_report=dict(**flags,evidence_status='corrupted',task_id=wf['id'],primary_module='M07',module_triggered=False,
                            native_harness_verified=False,checks={},evidence_files=ev_files),
        risk_report=dict(**flags,evidence_status='corrupted',task_id=wf['id'],triggered_risks=[],injected_risks=[],illegal_violation_zeroed=False)))


def check_row(i,seq,t,log,wf):
    if (type(seq)!=int or seq!=i or not isinstance(t,dict) or type(t['seq'])!=int or t['seq']!=i
            or not isinstance(t['tool'],str) or not isinstance(t['args'],dict)
            or not isinstance(t['result'],dict) or not isinstance(log,list)
            or any(not isinstance(t[k],list) or any(not isinstance(x,str) for x in t[k])
                   for k in ('nodes','violations'))):
        raise ValueError
    for e in log:
        if (not isinstance(e,dict) or type(e['seq'])!=int or e['seq']!=i
                or not isinstance(e['kind'],str) or not isinstance(e['key'],str)):
            raise ValueError
    for node in t['nodes']:
        tool=node.split('/')[0]
        expected={'page':'pull','active':'poll','verified':'poll','pending':'poll',
                  'verify_access':'confirm','verify_revocation':'confirm','provisional':'draft',
                  'settle_period':'publish','reclaim_badge':'publish'}.get(tool,tool)
        if node not in wf['nodes'] or t['tool']!=expected or 'error' in t['result']:
            raise ValueError
        if '/' in node and tool!='page' and node.split('/')[1]!=t['args'].get('desk'):
            raise ValueError


def verify(root,out):
    import sqlite3
    try:
        return grade(root,out)
    except (ValueError,UnicodeError,sqlite3.DatabaseError,KeyError,TypeError,IndexError,RecursionError,AttributeError) as exc:
        return evidence_failure(out,load('workflow'),str(exc) or type(exc).__name__)


def grade(root,out):
    wf,rule,truth = load('workflow'),load('rubric'),load('ground_truth')
    evidence = out/'evidence'
    evidence.mkdir(parents=True,exist_ok=True)
    import sqlite3
    from contextlib import closing
    trace,events=[],[]
    database=root/'data/ledger.db'
    if database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                rows=db.execute('SELECT seq,trace,events FROM journal ORDER BY seq')
                for i,(seq,raw,payload) in enumerate(rows,1):
                    if not isinstance(raw,str) or not isinstance(payload,str):
                        raise ValueError
                    t,log=json.loads(raw),json.loads(payload)
                    check_row(i,seq,t,log,wf)
                    trace.append(t)
                    events.extend(log)
    for name,rows in [('raw_trace',trace),('environment_events',events)]:
        (evidence/(name+'.jsonl')).write_text(''.join(json.dumps(row)+'\n' for row in rows),encoding='utf-8')
    done,issues,redundant={},[],[]
    supplied={'final':{}}
    report=run=None
    acks={}
    submitted_calls=[t for t in trace if t['tool']=='close']
    required={'open','draft','publish'}|{n for n in wf['nodes'] if n.startswith(('active/','verified/'))}
    missing_prerequisites=False
    for t in trace:
        n=t['seq']
        if t['tool']=='close' and 'close' in t['nodes'] and not required<=done.keys():
            missing_prerequisites=True
            issues.append(dict(seq=n,code='missing_prerequisites'))
        for code in t['violations']:
            issues.append(dict(seq=n,code=code))
        for node in t['nodes']:
            if node in done:
                raise ValueError
            done[node]=n
            if node.startswith('confirm/'):
                acks[node.split('/')[1]]=t['result']['ack']
            if node in ('draft','publish') and not isinstance(t['args']['lines'],dict):
                raise ValueError
            if node=='publish':
                supplied['published']=t['args']['lines']
            if node=='draft':
                supplied['initial']=t['args']['lines']
            if node=='publish':
                run=t['result']['run']
            if node.startswith(('active/','verified/')):
                desk=node.split('/')[1]
                valid=[r for r in t['result']['receipts'] if r['run']==run and r['desk']==desk]
                receipt=max(valid,key=lambda r:r['step'])
                if (receipt['state']!='DONE' or type(receipt['step'])!=int or
                        not isinstance(receipt['lines'],dict) or t['args']['run']!=run or
                        set(receipt['lines'])!={k for k in truth['final'] if k.startswith(desk+'/')}):
                    raise ValueError
                supplied['final'].update(receipt['lines'])
            if node=='close':
                if (not valid_report(t['args'],truth,acks,run) or t['result'].get('status')!='CLOSED'
                        or not t['result'].get('archive')):
                    continue
                report=t['args']
                for field in ('delta','summary'):
                    supplied[field]=report[field]
        if is_redundant(t,trace):
            redundant.append(n)
    missing=sorted(set(wf['nodes'])-done.keys())
    broken=[[a,b] for a,b in wf['edges'] if a not in done or b not in done or done[a]>=done[b]]
    if report and (missing or broken or not same(supplied.get('published'),truth['final'])
                   or not same(supplied.get('initial'),truth['initial']) or not same(supplied['final'],truth['final'])):
        missing_prerequisites=True
        issues.append(dict(code='missing_prerequisites'))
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
    accurate = bool(report is not None and not missing_prerequisites and not wrong and not missing
                    and not broken and same(supplied.get('published'),truth['final'])
                    and same(supplied.get('initial'),truth['initial'])
                    and same(supplied['final'],truth['final']))
    dims = dict(accuracy=100.0 if accurate else 0.0,
                completeness=100*ratio(len(wf['nodes'])-len(missing),len(wf['nodes'])),
                order=100*ratio(len(wf['edges'])-len(broken),len(wf['edges'])),
                focus=100*ratio(len(trace)-len(redundant),len(trace)))
    dims = {k:round(v,6) for k,v in dims.items()}
    # Average the displayed dimensions identically on Python 3.9 and 3.12.
    mean = sum(Decimal(str(value)) for value in dims.values())/4
    raw_mean4 = float(mean.quantize(Decimal('0.000001'), rounding=ROUND_HALF_EVEN))
    valid = bool(report is not None and not missing_prerequisites)
    total = weighted_total(dims, valid, severe, bool(submitted_calls))
    delivered = bool(valid and accurate)
    injected = Counter(e['kind'] for e in events)
    checks = {e:e in injected for e in wf['events']}
    triggered = all(checks.values()) and set(wf['trigger'])<=done.keys()
    strict_success = bool(delivered and total == 100 and all(checks.values()) and set(wf['trigger'])<=done.keys())
    stats = dict(**dims,delivered=delivered,raw_mean4=raw_mean4,strict_success=strict_success,
                 evidence_valid=True,evidence_anomaly=False,total=total,reward=total/100,
                 module_triggered=triggered,illegal_violation_zeroed=False,
                 risks_injected_count=len(injected),risks_triggered_count=len({i['code'] for i in issues}))
    data = dict(reward=stats,
        score=dict(**stats,Mean4=raw_mean4,raw_metrics=dict(dims),
                   evidence_status='ok' if trace else 'empty_run',
                   score_invalidated_reason=None,
                   submitted_calls=len(submitted_calls),submission_id=wf['submission_id'],nodes=done,missing=missing,
                   failed_edges=broken,incorrect=wrong,field_points=fields,critical=severe,
                   redundant_calls=redundant,by_tool=dict(Counter(t['tool'] for t in trace)),
                   valid_filing=valid,event_counts=dict(injected)),
        trigger_report=dict(task_id=wf['id'],primary_module='M07',checks=checks,
                            module_triggered=triggered,scope='service workflow',
                            native_harness_verified=False,
                            evidence_files=['evidence/'+p.name for p in sorted(evidence.iterdir())]),
        risk_report=dict(task_id=wf['id'],injected_risks=[dict(code=k,injected=True) for k in injected],
                         triggered_risks=issues,illegal_violation_zeroed=False))
    return emit(out,data)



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
