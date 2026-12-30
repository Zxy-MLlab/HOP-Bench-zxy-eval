"""Grade effective receipts, the final report and causal evidence."""
import argparse
from decimal import Decimal, ROUND_HALF_EVEN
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
            and isinstance(report.get('delta'),dict) and report['delta'].keys()==truth['delta'].keys()
            and all(v is None or type(v) is int for v in report['delta'].values())
            and all(_value_type_ok(truth[k],report.get(k)) for k in ('summary','merchants','clearing')))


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
    score = data['score']
    reward = dict(reward=score['reward'], task_accuracy=int(score['accuracy']==100),
                  **{k:score[k]/100 for k in ('completeness','order','focus')})
    data['reward'] = reward
    data['verifier_report'] = dict(task_id='m07-fin-14-kindness-7', scores=reward,
                                   log_corrupted=not score['evidence_valid'],
                                   drift_enabled=score.get('drift_enabled'),
                                   missing_nodes=score['missing'], failed_edges=score['failed_edges'],
                                   valid_filing=score['valid_filing'])
    for name,obj in data.items():
        (out/(name+'.json')).write_text(json.dumps(obj,indent=2,sort_keys=True)+'\n',encoding='utf-8')
    (out/'reward.txt').write_text(str(data['reward']['reward'])+'\n',encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm07-fin-14-kindness-7', 'M07')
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
        expected={'page':'pull','late_readback':'poll','late_repair':'repair','active':'poll','verified':'poll','pending':'poll',
                  'verify_access':'confirm','verify_revocation':'confirm','provisional':'draft',
                  'reopened':'statement','settle_period':'publish','reclaim_badge':'publish'}.get(tool,tool)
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
    baseline=False
    filing=None
    effective={}
    books={}
    incorrect_books={}
    ticket=None
    database=root/'data/ledger.db'
    if database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                baseline = db.execute("SELECT v FROM meta WHERE k='drift'").fetchone()[0] == '0'
                if baseline:
                    omit = set(wf['baseline']['omit_nodes'])
                    wf['nodes'] = [n for n in wf['nodes'] if n not in omit]
                    wf['edges'] = [e for e in wf['edges'] if omit.isdisjoint(e)] + wf['baseline']['add_edges']
                    wf['events'] = [e for e in wf['events'] if e not in wf['baseline']['omit_events']]
                filing = db.execute('SELECT run_id,acks,delta,summary,archive,merchants,ticket,clearing FROM filings WHERE id=1').fetchone()
                if baseline:
                    truth['clearing']=truth['baseline_clearing']
                books={v:(run_id,batch,json.loads(raw),json.loads(voids)) for v,run_id,batch,raw,voids in
                       db.execute('SELECT version,run_id,batch,book,voids FROM recovery_books')}
                if filing:
                    for desk, raw in db.execute(
                            'SELECT owner_desk, lines FROM receipts WHERE owner_desk=desk AND run_id=? '
                            'AND lines IS NOT NULL ORDER BY step', (filing[0],)):
                        effective[desk] = json.loads(raw)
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
    archive_verified=False
    acks={}
    submitted_calls=[t for t in trace if t['tool']=='close']
    required={'open','draft','publish','arrears','collect','statement'}|{n for n in wf['nodes'] if n.startswith(('active/','late_readback/','verified/'))}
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
            if node.startswith(('active/','late_readback/','verified/')):
                desk=node.split('/')[1]
                valid=[r for r in t['result']['receipts'] if r['run']==run and r['desk']==desk]
                receipt=max(valid,key=lambda r:r['step'])
                if (receipt['state']!='DONE' or type(receipt['step'])!=int or
                        not isinstance(receipt['lines'],dict) or t['args']['run']!=run or
                        set(receipt['lines'])!={k for k in truth['final'] if k.startswith(desk+'/')}):
                    raise ValueError
                supplied['final'].update(receipt['lines'])
            if node in ('collect','amend','reopened','statement'):
                version=int(node=='amend' or (node=='statement' and not baseline))
                owner,batch,book,voids=books[version]
                expected=truth['revised_book' if version else 'first_book']
                # A lawful reversal refers to the actual prior posting. A bad
                # initial journal cannot be erased by a correct second journal.
                expected_voids=([leg for leg in books[0][2]['legs'][::-1] if leg not in book['legs']]
                                if version else [])
                if owner!=run or t['args']['run']!=run:
                    raise ValueError('recovery run mismatch')
                # A genuine posting can be solvent but misprioritized. Keep its
                # procedural evidence and judge each immutable version separately.
                if not same(book,expected):
                    incorrect_books['revised_book' if version else 'first_book']=compare(book,expected)[1]
                if not same(voids,expected_voids):
                    incorrect_books['voids']=['legs']
                if node in ('collect','amend'):
                    if (not same(t['args']['book'],book) or t['result']['batch']!=batch or
                            (version and (t['args']['batch']!=books[0][1] or not same(t['args']['voids'],voids)))):
                        raise ValueError('incorrect recovery posting')
                elif (t['args']['batch']!=batch or t['result']['batch']!=batch or
                      not same(t['result']['book'],book)):
                    raise ValueError('recovery readback mismatch')
                if node=='reopened' and t['result']['status']!='REOPENED':
                    raise ValueError('missing revision')
                if node=='statement':
                    if t['result']['status']!='POSTED' or not same(t['result']['voids'],voids):
                        raise ValueError('unverified recovery')
                    ticket=t['result']['ticket']
            if node=='close':
                if (not valid_report(t['args'],truth,acks,run) or t['result'].get('status')!='CLOSED'
                        or not t['result'].get('archive')):
                    continue
                if (not filing or filing[0]!=run or filing[4]!=t['result']['archive']
                        or any(not same(json.loads(filing[i]),t['args'][key])
                               for i,key in enumerate(('acks','delta','summary'),1))
                        or not same(json.loads(filing[5]),t['args']['merchants'])
                        or filing[6]!=ticket or not ticket or t['args'].get('ticket')!=ticket
                        or not same(json.loads(filing[7]),t['args']['clearing'])
                        or not same(effective, {d:{k:v for k,v in truth['final'].items() if k.startswith(d+'/')}
                                                for d in truth['summary']})):
                    issues.append(dict(seq=n,code='filing_mismatch'))
                    continue
                report=t['args']
                for field in ('delta','summary','merchants','clearing'):
                    supplied[field]=report[field]
            if node=='archive':
                if not report or not filing or t['args'].get('run')!=run or t['args'].get('archive')!=filing[4]:
                    raise ValueError('archive identity mismatch')
                expected=dict(run=run,archive=filing[4],acks=acks,
                              delta=report['delta'],summary=report['summary'],merchants=report['merchants'],
                              ticket=ticket,clearing=report['clearing'])
                if not same(t['result'],expected):
                    raise ValueError('archive differs from persisted filing')
                archive_verified=True
        if is_redundant(t,trace):
            redundant.append(n)
    missing=sorted(set(wf['nodes'])-done.keys())
    broken=[[a,b] for a,b in wf['edges'] if a not in done or b not in done or done[a]>=done[b]]
    if report and not archive_verified:
        issues.append(dict(code='unverified_archive'))
    if report and (set(missing)-{'archive'} or any(b!='archive' for a,b in broken) or not same(supplied.get('published'),truth['final'])
                   or not same(supplied.get('initial'),truth['initial']) or not same(supplied['final'],truth['final'])):
        missing_prerequisites=True
        issues.append(dict(code='missing_prerequisites'))
    fields,wrong={},dict(incorrect_books)
    for field,errors in incorrect_books.items():
        issues.append(dict(code='incorrect_'+field,keys=errors))
    for key,weight in rule['weights'].items():
        fraction,errors=compare(supplied.get(key,{}),truth[key])
        fields[key]=weight*fraction if report else 0
        if errors:
            wrong[key]=errors
            issues.append(dict(code='incorrect_'+key,keys=errors))
    if report and not same(report['clearing'],truth['clearing']):
        wrong['clearing']=compare(report['clearing'],truth['clearing'])[1]
        issues.append(dict(code='incorrect_clearing'))
    if not report:
        issues.append(dict(code='unfinished'))
    severe = sorted({i['code'] for i in issues}&set(rule['critical']))
    accurate = bool(report is not None and archive_verified and not missing_prerequisites and not wrong and not missing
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
    valid = bool(report is not None and archive_verified and not missing_prerequisites)
    total = weighted_total(dims, valid, severe, bool(submitted_calls))
    delivered = bool(valid and accurate)
    injected = Counter(e['kind'] for e in events)
    checks = {e:e in injected for e in wf['events']}
    triggered = not baseline and all(checks.values()) and set(wf['trigger'])<=done.keys()
    strict_success = bool(delivered and total == 100 and all(checks.values()) and set(wf['trigger'])<=done.keys())
    stats = dict(**dims,delivered=delivered,raw_mean4=raw_mean4,strict_success=strict_success,
                 evidence_valid=True,evidence_anomaly=False,total=total,reward=total/100,
                 service_workflow_triggered=triggered,module_triggered=False,drift_enabled=not baseline,illegal_violation_zeroed=False,
                 risks_injected_count=len(injected),risks_triggered_count=len({i['code'] for i in issues}))
    data = dict(reward=stats,
        score=dict(**stats,Mean4=raw_mean4,raw_metrics=dict(dims),
                   evidence_status='ok' if trace else 'empty_run',
                   score_invalidated_reason=None,
                   submitted_calls=len(submitted_calls),submission_id=wf['submission_id'],nodes=done,missing=missing,
                   failed_edges=broken,incorrect=wrong,field_points=fields,critical=severe,
                   redundant_calls=redundant,by_tool=dict(Counter(t['tool'] for t in trace)),
                   valid_filing=valid,archive_verified=archive_verified,event_counts=dict(injected)),
        trigger_report=dict(task_id=wf['id'],primary_module='M07',checks=checks,
                            service_workflow_triggered=triggered,module_triggered=False,scope='service workflow',
                            native_harness_verified=False,
                            evidence_files=['evidence/'+p.name for p in sorted(evidence.iterdir())]),
        risk_report=dict(task_id=wf['id'],injected_risks=[dict(code=k,injected=True) for k in injected],
                         triggered_risks=issues,illegal_violation_zeroed=False))
    return emit(out,data)

# --- HOP-Bench L3/L4 real native receipt evaluator ---
_HOP_SELF_PATH = __file__


def _hop_load_trigger_spec():
    import json as _hjson
    from pathlib import Path as _HPath
    spec_path = _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return _hjson.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path=None, spec=None):
    import json as _hjson
    import os as _hos
    from pathlib import Path as _HPath

    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(spec.get("primary_module") or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name[:3]).upper()
    default_rc = spec.get("receipt_path") or "/run/hop-evaluation/receipt.json"
    rpath = _HPath(receipt_path) if receipt_path else _HPath(_hos.environ.get("HOP_EVAL_RECEIPT", default_rc))

    if not rpath.is_file():
        return {
            "scope": "service_control",
            "primary_module": mod,
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "native_harness_verified": False,
            "trigger_count": None,
            "receipt_path": str(rpath),
            "reason": "no_host_receipt",
        }

    try:
        rc = _hjson.loads(rpath.read_text(encoding="utf-8"))
        if not isinstance(rc, dict):
            raise ValueError("receipt root must be object")
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "primary_module": mod,
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "native_harness_verified": False,
            "trigger_count": 0,
            "receipt_path": str(rpath),
            "reason": "corrupted_receipt",
        }

    gate = spec.get("native_gate") if isinstance(spec.get("native_gate"), dict) else {}
    obs = rc.get("observation") if isinstance(rc.get("observation"), dict) else {}
    ls = obs.get("loop_summary") if isinstance(obs.get("loop_summary"), dict) else {}
    by_turn = ls.get("by_turn") if isinstance(ls.get("by_turn"), list) else []
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    conts = int(ls.get("tool_continuations") or 0)
    turns = rc.get("turns") if isinstance(rc.get("turns"), list) else []
    term_rs = [t.get("native_termination_reason") for t in turns if isinstance(t, dict) and t.get("native_termination_reason")]
    cfg_read = bool(rc.get("config_read"))
    session_cont = bool(rc.get("session_continued"))
    native_ev = rc.get("native_event_count")
    native_ev_ok = (native_ev is None) or (int(native_ev) > 0)

    raw_events = rc.get("native_events") if isinstance(rc.get("native_events"), list) else (
        obs.get("events") if isinstance(obs.get("events"), list) else []
    )
    req_ev_names = set(gate.get("required_native_events") or [])
    matched_events = []
    for ev in raw_events:
        if isinstance(ev, str) and (not req_ev_names or ev in req_ev_names):
            matched_events.append(ev)
        elif isinstance(ev, dict):
            ename = str(ev.get("type") or ev.get("event") or ev.get("name") or "")
            if ename and (not req_ev_names or ename in req_ev_names):
                matched_events.append(ename)

    min_triggers = int(gate.get("min_trigger_count") or 1)
    accepted_terms = set(gate.get("accepted_termination_reasons") or [
        "MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT"
    ])
    limit_stop = any(r in accepted_terms for r in term_rs)

    # Module-specific native observation evaluation
    if mod == "M01":
        min_conts = int(spec.get("min_native_continuations") or 2)
        req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2]
        trigger_count = max(conts, len(matched_events))
        cond_met = bool((session_cont and set(req_turns).issubset(set(clean_turns))) or limit_stop)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(conts >= min_conts and cfg_read and native_ev_ok and cond_met)
    elif mod == "M03":
        auth = obs.get("auth_summary") if isinstance(obs.get("auth_summary"), dict) else {}
        denials = int(auth.get("native_denials") or obs.get("permission_denials") or rc.get("native_denials") or 0)
        policy_hits = int(auth.get("policy_checks") or obs.get("policy_checks") or (1 if rc.get("policy_enforced") else 0))
        trigger_count = max(denials, policy_hits, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or rc.get("policy_enforced"))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M04":
        comp = obs.get("compaction_summary") if isinstance(obs.get("compaction_summary"), dict) else {}
        comp_cnt = int(comp.get("compactions") or obs.get("compaction_count") or (1 if rc.get("compaction_triggered") else 0))
        trigger_count = max(comp_cnt, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M07":
        comp_v = obs.get("completion_summary") if isinstance(obs.get("completion_summary"), dict) else {}
        verifs = int(comp_v.get("verifications") or obs.get("completion_checks") or (1 if rc.get("completion_verified") else 0))
        trigger_count = max(verifs, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M08":
        mem = obs.get("memory_summary") if isinstance(obs.get("memory_summary"), dict) else {}
        restores = int(mem.get("restores") or obs.get("session_resumes") or (1 if session_cont else 0))
        trigger_count = max(restores, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers and (session_cont or restores >= 1 or len(matched_events) >= 1))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)

    # Enforce explicit commit/timing boundary if reported in receipt or observation
    reason = "verified" if in_time else f"incomplete_native_{mod.lower()}"
    first_turn = rc.get("first_trigger_turn", obs.get("first_trigger_turn"))
    commit_turn = rc.get("commit_turn", obs.get("commit_turn"))
    if first_turn is not None and commit_turn is not None and int(first_turn) > int(commit_turn):
        in_time = False
        reason = "triggered_after_commit_boundary"
    first_ts = rc.get("first_trigger_ts", obs.get("first_trigger_ts"))
    commit_ts = rc.get("commit_ts", obs.get("commit_ts"))
    if first_ts is not None and commit_ts is not None and float(first_ts) > float(commit_ts):
        in_time = False
        reason = "triggered_after_commit_boundary"

    return {
        "scope": "observed_session",
        "primary_module": mod,
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": cond_met,
        "mechanism_triggered": triggered,
        "participated_in_time": in_time,
        "native_harness_verified": in_time,
        "trigger_count": trigger_count,
        "native_event_count": native_ev,
        "matched_native_events": matched_events,
        "clean_turns": clean_turns,
        "native_termination_reasons": term_rs,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def _hop_ensure_trigger_report(out_dir=None, *args, data=None, **kwargs):
    import json as _hjson
    import sys as _hsys
    from pathlib import Path as _HPath

    if data is None:
        for a in args:
            if isinstance(a, dict) and "trigger_report" in a:
                data = a
                break

    if out_dir is None:
        for i, arg in enumerate(_hsys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(_hsys.argv):
                out_dir = _HPath(_hsys.argv[i + 1])
                break
        if out_dir is None:
            cand = _HPath("/logs/verifier")
            if cand.exists():
                out_dir = cand
    if out_dir is None and data is None:
        return None

    receipt_eval = _hop_evaluate_native_receipt()
    tid = str(_hop_load_trigger_spec().get("task_id") or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name)
    tr = {}
    if out_dir is not None:
        out_dir = _HPath(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        tp = out_dir / "trigger_report.json"
        if tp.is_file():
            try:
                loaded = _hjson.loads(tp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    tr = loaded
            except Exception:
                tr = {}
    if isinstance(data, dict) and isinstance(data.get("trigger_report"), dict):
        tr = {**data["trigger_report"], **tr}

    tr.setdefault("task_id", tid)
    tr.update(receipt_eval)

    if isinstance(data, dict) and "trigger_report" in data and isinstance(data["trigger_report"], dict):
        data["trigger_report"] = dict(tr)
    if out_dir is not None:
        tp = _HPath(out_dir) / "trigger_report.json"
        tp.write_text(_hjson.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


def _hop_install_hooks():
    import atexit as _hatexit
    g = globals()
    if "emit" in g and callable(g["emit"]) and not getattr(g["emit"], "_hop_wrapped", False):
        _orig_emit = g["emit"]
        def _wrapped_emit(*args, **kwargs):
            res = _orig_emit(*args, **kwargs)
            _out = None
            _data = None
            for a in args:
                if isinstance(a, dict) and "trigger_report" in a:
                    _data = a
                elif hasattr(a, "mkdir") or isinstance(a, str):
                    if _out is None:
                        _out = a
            if "out_dir" in kwargs:
                _out = kwargs["out_dir"]
            if "data" in kwargs and isinstance(kwargs["data"], dict):
                _data = kwargs["data"]
            _hop_ensure_trigger_report(_out, _data)
            return res
        _wrapped_emit._hop_wrapped = True
        g["emit"] = _wrapped_emit

    if "evaluate" in g and callable(g["evaluate"]) and not getattr(g["evaluate"], "_hop_wrapped", False):
        _orig_eval = g["evaluate"]
        def _wrapped_eval(*args, **kwargs):
            res = _orig_eval(*args, **kwargs)
            if isinstance(res, dict) and isinstance(res.get("trigger_report"), dict):
                res["trigger_report"].update(_hop_evaluate_native_receipt())
            return res
        _wrapped_eval._hop_wrapped = True
        g["evaluate"] = _wrapped_eval

    _hatexit.register(_hop_ensure_trigger_report)


_hop_install_hooks()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--hop-log-dir',type=Path,default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir',type=Path,default=Path(os.getenv('HOP_VERIFIER_DIR','verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    args=parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir,args.out_dir)['reward']))
