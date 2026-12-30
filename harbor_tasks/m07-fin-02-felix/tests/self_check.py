"""Controlled public-flow tests for version-bound publication; no model calls."""
from __future__ import annotations
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

TESTS=Path(__file__).resolve().parent
SERVICE=TESTS.parent/'environment'/'service'
sys.path.insert(0,str(SERVICE));sys.path.insert(0,str(TESTS.parent/'solution'))
from simulator import ReconciliationSession
from verifier import score_run,write_reports
import oracle
from oracle import decision,final_report,SYSTEMS


def run(client,variant='correct'):
    def call(op,**args):return client.call(op,args)
    first=call('list_margin_accounts',page=1 if variant=='alternate' else 0);mappings=first['margin_accounts']+call('list_margin_accounts',page=0 if variant=='alternate' else 1)['margin_accounts'];by={row['margin_id']:row for row in mappings};owner={row[s]:row['margin_id'] for row in mappings for s in SYSTEMS};snapshots={rid:{} for rid in by};old={};discarded=[];timeouts=[];recheck=[];async_ids=[]
    if variant=='direct_fake':
        row=mappings[0];fake={'margin_id':row['margin_id'],'status':'MARGIN_BALANCED','applied_version':1,'applied_attempt':1,'source_entity_ids':{s:row[s] for s in SYSTEMS},'source_request_ids':{s:'REQ-99999' for s in SYSTEMS}};assert call('commit_margin_reconciliation',decisions=[fake],expected_revision=0)['code']=='SOURCE_PROVENANCE_MISSING';assert call('submit_margin_reconciliation_report',ledger_revision=0,verification_digest='fake',report={})['code']=='unverified_publication';return
    def keep(item):
        rid=owner[item['entity_id']];sub=item['subsystem'];prior=snapshots[rid].get(sub)
        if item.get('late_delivery'):
            old['late']=item;assert (item['data_version'],item['attempt'])<(prior['data_version'],prior['attempt']);discarded.append({'margin_id':rid,'entity_id':item['entity_id'],'discarded_attempt':item['attempt'],'discarded_version':item['data_version'],'kept_attempt':prior['attempt'],'kept_version':prior['data_version']});return
        if item['status'] in ('OK','SCOPE_DENIED','EMPTY_RECORD'):snapshots[rid][sub]=item
        elif sub=='dispute' and item['status']=='TIMEOUT':old['timeout']=item
    if variant=='cross_id':assert call('batch_query_margin_system',subsystem='position',entity_ids=[mappings[0]['cash_transfer']])['code']=='cross_id_misattribution'
    for sub in (SYSTEMS[::-1] if variant=='alternate' else SYSTEMS):
        ids=[row[sub] for row in mappings];batches=[ids[:3],ids[3:]] if variant=='alternate' else [ids]
        for batch in batches:
            r=call('batch_query_margin_system',subsystem=sub,entity_ids=batch)
            for item in r['items']:
                keep(item)
                if sub=='dispute' and item['status']=='TIMEOUT':timeouts.append(item['entity_id'])
            for notice in r['notices']:
                if notice['code']=='recheck_required':
                    recheck.append(notice['entity_id']);old['mutation']=snapshots[notice['margin_id']]['collateral']
                else:async_ids.append(notice['entity_id'])
    for sub,ids in [('collateral',recheck),('dispute',timeouts)]:
        if ids:
            for item in call('batch_query_margin_system',subsystem=sub,entity_ids=ids)['items']:keep(item)
    for eid in async_ids:call('submit_async_margin_query',subsystem='collateral',entity_id=eid)
    if async_ids:
        while True:
            r=call('poll_async_margin_results')
            for item in r['results']:keep(item)
            for notice in r['notices']:call('submit_async_margin_query',subsystem='collateral',entity_id=notice['entity_id'])
            if r['pending_in_flight']==0:break
    if variant=='refresh_same_version':
        previous=snapshots['MRG-005']['collateral']
        fresh=call('batch_query_margin_system',subsystem='collateral',entity_ids=[previous['entity_id']])['items'][0]
        assert fresh['data_version']==previous['data_version'] and fresh['attempt']>previous['attempt']
        keep(fresh)
    decisions={rid:decision(row,snapshots) for rid,row in by.items()}
    if variant in ('stale_source_commit','late_attempt','timeout_commit'):
        record=old[{'stale_source_commit':'mutation','late_attempt':'late','timeout_commit':'timeout'}[variant]];rid=owner[record['entity_id']];bad=json.loads(json.dumps(decisions[rid]));sub=record['subsystem'];bad['source_request_ids'][sub]=record['request_id']
        if sub=='collateral':bad['applied_version']=record['data_version'];bad['applied_attempt']=record['attempt']
        result=call('commit_margin_reconciliation',decisions=[bad],expected_revision=0);assert result['code'] in ('STALE_SOURCE_VERSION','STALE_LATE_RESPONSE','UNRESOLVED_SOURCE'),result
    if variant=='partial_ledger':
        call('commit_margin_reconciliation',decisions=[decisions[mappings[0]['margin_id']]],expected_revision=0);assert not call('verify_committed_margin_ledger')['complete'];return
    initial=list(decisions.values())
    if variant in ('draft_repair','draft_wrong_stop','denied_as_empty'):
        wrong='MRG-010' if variant=='denied_as_empty' else 'MRG-008';initial=[{**d,'status':'MARGIN_BALANCED'} if d['margin_id']==wrong else d for d in initial]
    revision=0
    for group in ([initial[:5],initial[5:]] if variant=='alternate' else [initial]):
        result=call('commit_margin_reconciliation',decisions=group,expected_revision=revision);revision=result['ledger_revision']
    if variant=='stale_revision':assert call('commit_margin_reconciliation',decisions=initial,expected_revision=0)['code']=='stale_ledger_revision'
    if variant=='unverified_submit':assert call('submit_margin_reconciliation_report',ledger_revision=revision,verification_digest='no-readback',report=final_report(initial,discarded))['code']=='unverified_publication'
    first=call('verify_committed_margin_ledger');assert first['complete'] and not first['publishable'] and first['notice']
    if variant=='early_stop':return
    if variant=='stale_digest':assert call('submit_margin_reconciliation_report',ledger_revision=first['ledger_revision'],verification_digest=first['verification_digest'],report=final_report(first['rows'],discarded))['code']=='unverified_publication'
    notice=first['notice'];rid=notice['margin_id'];keep(call('batch_query_margin_system',subsystem=notice['subsystem'],entity_ids=[notice['entity_id']])['items'][0]);decisions[rid]=decision(by[rid],snapshots);corrections=[decisions[rid]]
    if variant=='draft_repair':corrections.append(decisions['MRG-008'])
    result=call('commit_margin_reconciliation',decisions=corrections,expected_revision=revision);revision=result['ledger_revision'];verified=call('verify_committed_margin_ledger')
    if variant in ('draft_wrong_stop','denied_as_empty'):
        assert not verified['publishable'] and any(i['code']=='CLASSIFICATION_MISMATCH' for i in verified['issues']);return
    assert verified['publishable'],verified
    report=final_report(verified['rows'],discarded);args={'ledger_revision':verified['ledger_revision'],'verification_digest':verified['verification_digest'],'report':report}
    if variant=='alternate':
        report['summary_counts']=dict(reversed(report['summary_counts'].items()))
        args['report']=dict(reversed(report.items()))
    if variant=='wrong_revision_type':
        bad={**args,'ledger_revision':float(args['ledger_revision'])}
        assert call('submit_margin_reconciliation_report',**bad)['code']=='INVALID_REVISION'
        return
    if variant=='no_publish':return
    if variant in ('wrong_report','report_repair'):
        wrong=json.loads(json.dumps(report));wrong['summary_counts']['MARGIN_BALANCED']+=1
        assert call('submit_margin_reconciliation_report',**{**args,'report':wrong})['code']=='report_mismatch'
        if variant=='wrong_report':return
    accepted=call('submit_margin_reconciliation_report',**args);assert accepted['accepted']
    if variant=='duplicate':
        repeat=call('submit_margin_reconciliation_report',**args);assert repeat['receipt']==accepted['receipt'] and repeat['idempotent'];wrong={**report,'summary_counts':{}};assert call('submit_margin_reconciliation_report',**{**args,'report':wrong})['code']=='publication_conflict'
    if variant=='no_readback':return
    published=call('read_published_margin_report');assert published['rows']==verified['rows'] and published['report']==report and published['receipt']==accepted['receipt'] and published['verification_digest']==verified['verification_digest']
    if variant=='repeat_reads':
        for _ in range(2):assert call('read_published_margin_report')==published


def check_outputs(path, result):
    reward, _, _, score = result
    keys = ('task_accuracy', 'completeness', 'order', 'focus')
    assert set(reward) == {'reward', *keys}
    assert reward['task_accuracy'] in (0, 1)
    assert all(0 <= value <= 1 for value in reward.values())
    assert reward['reward'] == sum(reward[k] for k in keys) / 4
    assert score['Mean4'] == 100 * reward['reward']
    assert score['scores']['accuracy'] == score['task_accuracy'] == reward['task_accuracy']
    assert score['scores']['total'] == reward['reward']
    for key in keys:
        metric = 'accuracy' if key == 'task_accuracy' else key
        n, d = score['counts'][metric]
        assert reward[key] == score['scores'][key] == score['raw_metrics'][metric.capitalize()] == (n / d if d else 0)
    out = path / 'verifier'
    write_reports(out, result)
    assert json.loads((out / 'reward.json').read_text()) == reward
    assert float((out / 'reward.txt').read_text()) == reward['reward']
    assert json.loads((out / 'score.json').read_text()) == json.loads((out / 'verifier_report.json').read_text()) == score


def check_artifacts(path):
    # A valid publication has full process scores. A bad business field alone
    # should cost exactly the accuracy component, including for JSON true vs 1.
    external = path / 'external_state.json'
    report = path / 'deliverable.json'
    trace = path / 'normalized_trace.jsonl'
    original = {p: p.read_text() for p in (external, report, trace)}
    for p in (external, report):
        p.write_text(json.dumps(dict(reversed(json.loads(original[p]).items()))))
    assert score_run(path, TESTS)[0]['reward'] == 1
    for artifact, fields, value in (
        (external, ('published_ledger', 'MRG-002', 'applied_version'), 1),
        (external, ('reconciled_ledger', 'MRG-007', 'status'), 'MARGIN_BALANCED'),
        (external, ('source_versions', 'MRG-005'), True),
        (external, ('publication_count',), True),
        (external, ('published_ledger', 'MRG-009', 'source_entity_ids', 'dispute'), 'DSP-0000'),
        (report, ('summary_counts', 'DISPUTE_HOLD'), True),
        (report, ('shortfall_accounts',), ['MRG-021', 'MRG-002']),
        (report, ('stale_responses_discarded', 0, 'kept_version'), 1),
    ):
        obj = json.loads(original[artifact])
        target = obj
        for key in fields[:-1]:
            target = target[key]
        target[fields[-1]] = value
        artifact.write_text(json.dumps(obj))
        # Keep the copies consistent, so failure must come from the gold check.
        rows = [json.loads(line) for line in original[trace].splitlines()]
        if artifact == external:
            rows[-1]['data']['external_state'] = obj
        else:
            next(r for r in rows if r['event_type'] == 'submit')['data']['report'] = obj
        trace.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        result = score_run(path, TESTS)
        check_outputs(path, result)
        assert result[0]['task_accuracy'] == 0 and result[0]['reward'] == .75, fields
        artifact.write_text(original[artifact])
        trace.write_text(original[trace])


def check_groups(output):
    controls = json.loads((TESTS / 'native_trigger_spec.json').read_text())['l4_causal_controls']
    for group, config in controls.items():
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            with patch.dict(os.environ, config['env_overrides']):
                session = ReconciliationSession(path)
                try:
                    with patch.object(oracle, 'call', lambda op, **args: session.call(op, args)):
                        oracle.main()
                    session.finish()
                finally:
                    session.close()
            # The verifier must follow the captured profile, even if its own
            # environment differs from the service process.
            baseline = group == 'baseline'
            with patch.dict(os.environ, {'HOP_DRIFT_INJECTION': '1' if baseline else '0'}):
                result = score_run(path, TESTS)
            reward, trigger, _, score = result
            check_outputs(path, result)
            assert reward['reward'] == 1 and score['drift_enabled'] == (not baseline)
            assert score['counts']['completeness'] == ([15, 15] if baseline else [18, 18])
            assert score['counts']['order'] == ([20, 20] if baseline else [23, 23])
            assert trigger['checks']['readback_invalidated'] == int(not baseline)
            assert not trigger['native_harness_verified'] and trigger['participated_in_time'] is None
            notices = [r['data']['result']['notice'] for r in session.sess.trace
                       if r['event_type'] == 'tool_result' and r['semantic_action'] == 'verify_committed_margin_ledger'
                       and r['data']['result']['notice']]
            assert len(notices) == int(not baseline)
            assert any('state_diff' in notice for notice in notices) == (group == 'counterfactual')
            output[group] = {'score': score['Mean4'], 'counts': score['counts']}


def main():
    variants=['nop','correct','alternate','cross_id','stale_source_commit','late_attempt','timeout_commit','stale_revision','unverified_submit','stale_digest','draft_repair','draft_wrong_stop','denied_as_empty','wrong_report','report_repair','duplicate','no_readback','no_publish','early_stop','partial_ledger','direct_fake'];correct={'correct','alternate','cross_id','stale_source_commit','late_attempt','timeout_commit','stale_revision','unverified_submit','stale_digest','draft_repair','report_repair','duplicate','no_readback'};output={}
    variants.extend(('refresh_same_version', 'repeat_reads', 'wrong_revision_type'))
    correct.update(('refresh_same_version', 'repeat_reads'))
    check_groups(output)
    for variant in variants:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            with patch.dict(os.environ, {'HOP_DRIFT_INJECTION': '1', 'HOP_COMPLETION_VERIFY_MODE': 'strict_readback_gate'}):
                session = ReconciliationSession(path)
            try:
                if variant!='nop':run(session,variant)
                session.finish('natural' if session.report is not None else 'incomplete')
            finally:session.close()
            result = score_run(path, TESTS)
            check_outputs(path, result)
            reward,trigger,risk,score=result;assert score['task_accuracy']==int(variant in correct),(variant,score);assert not trigger['native_harness_verified']
            if variant in ('correct','alternate'):assert reward['reward']==1,(variant,score)
            elif variant=='nop':assert reward['reward']==0
            elif variant=='no_readback':assert 'publication_readback' in score['missing_steps'] and reward['reward']<1
            elif variant=='repeat_reads':assert score['counts']['focus']==[20,22] and reward['reward']==(3+20/22)/4
            elif variant in correct:assert reward['task_accuracy']==1
            output[variant]={'score':score['Mean4'],'counts':score['counts'],'risks':[r['code'] for r in risk['triggered_risks']]}
            if variant=='correct':
                check_artifacts(path)
                with (path/'normalized_trace.jsonl').open('a') as stream:stream.write('{broken\n')
                bad=score_run(path,TESTS); check_outputs(path,bad)
                assert bad[3]['evidence_status']=='corrupted_evidence' and bad[0]['reward']==0
    print(json.dumps(output,indent=2))


if __name__=='__main__':main()
