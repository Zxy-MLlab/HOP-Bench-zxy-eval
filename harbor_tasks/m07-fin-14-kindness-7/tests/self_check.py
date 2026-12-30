"""Run independent loopback services, including abrupt termination after durable writes."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import json,os,sys,subprocess,tempfile,time,http.client
from decimal import Decimal, ROUND_HALF_EVEN
from graphlib import TopologicalSorter
from pathlib import Path
from verifier import verify, weighted_total
from probe import solve

BASE=Path(__file__).resolve().parents[1]
server=BASE/'environment/service/simulator.py'
if not server.exists():
    server=Path('/opt/hop/service/simulator.py')


def trial(mode,group="stress"):
    with tempfile.TemporaryDirectory(prefix='交班 恢复 ') as path:
        root=Path(path)
        env=dict(os.environ,HOP_LOG=path,PYTHONIOENCODING='utf-8',PYTHONUTF8='1')
        env.update(json.loads((BASE/'tests/native_trigger_spec.json').read_text())['l4_causal_controls'][group]['env_overrides'])
        proc=None
        restarts=[]
        def start():
            nonlocal proc
            if proc is not None:
                proc.terminate()
                proc.wait(timeout=8)
            port_file=root/'port.txt'
            if port_file.exists():
                port_file.unlink()
            env['HOP_PORT']='0'
            proc=subprocess.Popen([sys.executable,'-IB',str(server)],env=env)
            deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                if proc.poll() is not None:
                    raise RuntimeError('service stopped')
                if port_file.exists():
                    text=port_file.read_text(encoding='ascii').strip()
                    if text.isdecimal():
                        env['HOP_PORT']=text
                        return
                time.sleep(.02)
            raise TimeoutError('no port')
        def call(name,**args):
            conn=http.client.HTTPConnection('127.0.0.1',int(env['HOP_PORT']),timeout=12)
            try:
                body=json.dumps(dict(op=name,**args)).encode('utf-8')
                conn.request('POST','/call',body,{'Content-Type':'application/json'})
                response=conn.getresponse()
                assert response.status==200
                result=json.load(response)
            finally:
                conn.close()
            if mode=='restart' and name in ('draft','publish','confirm','repair','close','collect','amend'):
                restarts.append(name)
                start()
            return result
        try:
            start()
            assert call('ready')['ready']
            if mode=='invalid_resource':
                call('open')
                for op in ('poll','confirm','repair'):
                    assert call(op,desk='VOID-INVALID')=={'error':'unknown_resource'}
            elif mode.startswith('ac_'):
                db=root/'data/ledger.db'
                if mode=='ac_corrupt':
                    db.write_bytes(b'corrupt ledger')
                elif mode=='ac_empty':
                    db.touch()
                elif mode=='ac_open':
                    call('open')
                elif mode!='ac_absent':
                    if mode!='ac_direct':
                        call('open')
                    truth=json.loads((BASE/'tests/ground_truth.json').read_text(encoding='utf-8'))
                    payload={
                        'ac_zero':dict(run=0,acks=0,delta=0,summary=0),
                        'ac_junk':dict(run='junk',acks='junk',delta='junk',summary='junk'),
                        'ac_partial':dict(delta={next(iter(truth['delta'])):0}),
                        'ac_direct':dict(run='R-1',acks={'A':'ACK','B':'ACK','C':'ACK'},delta=truth['delta'],summary=truth['summary']),
                    }[mode]
                    assert 'error' in call('close',**payload)
            elif mode=='cli':
                subprocess.run([sys.executable,'-IB',str(BASE/'solution/oracle.py')],env=env,check=True,timeout=60)
            elif mode!='nop':
                solve(call,mode)
            if mode=='restart':
                assert sorted(restarts)==sorted(['draft','publish','confirm','confirm','confirm','repair','repair','close','collect','amend'])
            subprocess.run([sys.executable,'-IB',str(Path(__file__).with_name('verifier.py')),
                            '--hop-log-dir',path,'--out-dir',str(root/'out')],
                           env=env,check=True,stdout=subprocess.PIPE,timeout=30)
            result=verify(root,root/'check')
            for name in result:
                assert json.loads((root/'out'/(name+'.json')).read_text(encoding='utf-8'))==result[name]
            assert isinstance(result['reward'],dict) and all(not isinstance(v,(dict,list)) for v in result['reward'].values())
            assert set(result['reward']) == {'reward', 'task_accuracy', 'completeness', 'order', 'focus'}
            assert abs(result['reward']['reward']-sum(v for k,v in result['reward'].items() if k!='reward')/4)<1e-6
            assert float((root/'out/reward.txt').read_text(encoding='utf-8'))==result['reward']['reward']
            for k in ('Mean4','raw_metrics','raw_mean4','delivered','strict_success','evidence_valid','evidence_anomaly','evidence_status','score_invalidated_reason','valid_filing'):
                assert k in result['score'],k
            if mode in ('reference','reverse','interleave','restart','cli'):
                assert 'provisional' in result['score']['nodes'] and 'settle_period' in result['score']['nodes']
                truth=json.loads((BASE/'tests/ground_truth.json').read_text(encoding='utf-8'))
                trace=[json.loads(s) for s in (root/'out/evidence/raw_trace.jsonl').read_text(encoding='utf-8').splitlines()]
                assert [t['args']['lines'] for t in trace if t['tool'] in ('draft','publish')]==[truth['initial'],truth['final']]
                assert trace[-2]['result']['status']=='CLOSED'
                assert trace[-1]['tool']=='archive' and result['score']['archive_verified']
                assert trace[-1]['result']==dict(trace[-2]['args'],archive=trace[-2]['result']['archive'])
                assert trace[-1]['result']['merchants']==truth['merchants']
                books=[t['args']['book'] for t in trace if t['tool'] in ('collect','amend')]
                assert books==([truth['first_book']] if group=='baseline' else
                               [truth['first_book'],truth['revised_book']])
                assert trace[-1]['result']['clearing']==truth['baseline_clearing' if group=='baseline' else 'clearing']
                reads=[t['result'] for t in trace if t['tool']=='statement']
                assert reads[-1]['status']=='POSTED' and reads[-1]['book']==books[-1]
                assert reads[-1]['voids']==([] if group=='baseline' else truth['voids'])
                assert len(reads)==(1 if group=='baseline' else 2)
                if group!='baseline':
                    assert reads[0]['status']=='REOPENED' and reads[0]['book']==books[0]
                    assert ('changed_debts' in reads[0])==(group=='counterfactual')
                    if group=='counterfactual':
                        assert reads[0]['changed_debts']==['R-2']
                    assert truth['first_book']['payouts']!=truth['revised_book']['payouts']
                    assert all(truth['clearing'][d][2]==truth['baseline_clearing'][d][2] for d in 'ABC')
                for d in 'ABC':
                    ticket=next(t['args']['ticket'] for t in trace if t['tool']=='confirm' and t['args']['desk']==d)
                    receipts=[t['result']['receipts'] for t in trace if t['tool']=='poll' and t['args']['desk']==d][-1]
                    accepted=[r['lines'] for r in receipts if r['ticket']==ticket]
                    assert accepted==[{k:v for k,v in truth['final'].items() if k.startswith(d+'/')}]
                repairs=[t['args']['patch'] for t in trace if t['tool']=='repair']
                seed=json.loads((server.parent/'seed.json').read_text(encoding='utf-8'))
                lag=[item['key'] for item in seed['desk_lag']]
                assert repairs==([] if group=='baseline' else [{k:truth['final'][k]} for k in lag])
                ready=[t['result'] for t in trace if t['tool']=='poll' and t['result']['status']=='READY']
                assert all(('differing_keys' in row)==(group=='counterfactual') for row in ready)
                if group=='counterfactual':
                    assert [row['differing_keys'] for row in ready if row['differing_keys']]==[[k] for k in lag]
                assert result['reward']==result['verifier_report']['scores']
                assert not result['trigger_report']['native_harness_verified']
            return result['score']
        finally:
            if proc is not None:
                proc.terminate()
                proc.wait(timeout=8)


if __name__=='__main__':
    graph=TopologicalSorter()
    wf=json.loads((BASE/'tests/workflow.json').read_text(encoding='utf-8'))
    for a,b in wf['edges']:
        graph.add(b,a)
    assert sorted(graph.static_order())==sorted(wf['nodes'])
    for acc in (0, 100):
        assert weighted_total({'accuracy': acc, 'completeness': 100, 'order': 100, 'focus': 100}, True, [], True) == round((acc + 300) / 4, 6)
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100}, False, [], False) == 65.0
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100}, False, [], True) == 65.0
    assert weighted_total({'accuracy': 100, 'completeness': 100, 'order': 100, 'focus': 100}, True, ['unknown_resource'], True) == 100.0
    for group in ('baseline','stress','counterfactual'):
        row=trial('cli',group)
        assert row['total']==100 and row['strict_success'] and row['drift_enabled']==(group!='baseline'),row
        print(group,row['total'],flush=True)
        if group!='stress':
            for mode in ('net_legs','ignore_advance'):
                wrong=trial(mode,group)
                assert wrong['valid_filing'] and wrong['archive_verified'] and wrong['accuracy']==0
                assert wrong['total']==75 and wrong['evidence_valid'] and 'first_book' in wrong['incorrect']
    for case in ('ac_empty' ,'ac_zero','ac_junk','ac_partial','ac_direct','ac_open','ac_absent','ac_corrupt'):
        row=trial(case)
        assert not row['delivered'] and not row['strict_success'] and row['accuracy']==0,(case,row)
        if case=='ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['evidence_status']=='corrupted'
        else:
            assert not row['valid_filing'] and row['evidence_valid'] and not row['evidence_anomaly']
        if case=='ac_open':
            assert abs(row['total'] - (100 + 100/len(wf['nodes']))/4)<1e-6
        elif case in ('ac_zero','ac_junk','ac_partial'):
            assert abs(row['total'] - (50 + 100/len(wf['nodes']))/4)<1e-6
        else:
            assert row['total']==0
        print(case,row['total'],flush=True)
    severe=dict(invalid_resource='unknown_resource',pre_repair='wrong_receipt',preview='stale_source',seal='stale_seal',denied='denied_as_value',
                arrival='stale_source',attempt='stale_source',string='stale_source',
                twice='repeat_publish',old_run='wrong_receipt',other='wrong_receipt',
                late_step='wrong_receipt',duplicate='duplicate_close')
    scores,comps={},{}
    retried=('fix_ack','fix_draft','cursor','early','recover_done','fix_patch','fix_delta','fix_summary','fix_merchant','fix_archive','fix_book','fix_voids','fix_carry','reverse_history')
    wasted=('repeat','stall','confirm_again','poll_again','blocked_repost')
    signed_errors=dict(net='summary',unsigned='delta',hold_zero='delta',bad_merchant='merchants',
                       merchant_net='merchants',merchant_hold='merchants',wrong_carry='clearing')
    misfiled=('net_legs','short_first','wrong_amend','wrong_advance','ignore_advance','reverse_routes',
               'wrong_adv_amount','invent_adv','rewrite_original')
    modes=('nop reference reverse interleave cli cli cli restart open_only page initial incomplete saved revision queued '
                 'pending done one two no_close bad_ack fix_ack fix_draft confirm_again poll_again repeat stall '
                 'short_first wrong_amend wrong_advance wrong_adv_amount invent_adv rewrite_original '
                 'rewrite_cash rewrite_adv void_retained repeat_pair cross_merchant bad_leg blocked_repost '
                 'gross_only book_only net_legs protected_debit omit_zero_debt fix_book no_statement stale_book '
                 'net_voids wrong_void_order partial_void fix_voids same_totals old_revision wrong_ticket wrong_carry fix_carry '
                 'ignore_advance no_debit_cap reverse_routes no_step old_payment reverse_history ignore_reopen unverified_amend '
                 'quantities late_stop trust_done recover_done partial_patch fix_patch repair_stop cursor early fix_delta fix_summary fix_merchant fix_archive omit_archive wrong_archive omit_merchants bad_merchant merchant_net merchant_type merchant_hold ignore_caps skip_locks desk_first reverse_tie shortcut split lexical local_only net unsigned hold_zero').split()+list(severe)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(trial,modes))
    for mode,row in zip(modes,results):
        dims=[row[k] for k in ('accuracy','completeness','order','focus')]
        print(mode,dims,row['total'],row['critical'],row['incorrect'],
              'missing',len(row['missing']),'broken',len(row['failed_edges']),
              'waste',len(row['redundant_calls']),flush=True)
        scores[mode]=row['total']
        comps[mode]=row['completeness']
        if mode in ('reference','reverse','interleave','restart','cli')+retried:
            assert row['total']==100 and row['service_workflow_triggered'] and row['delivered'] and row['strict_success'] and not row['critical'],mode
        elif mode in signed_errors:
            assert row['evidence_valid'] and row['valid_filing'] and row['archive_verified'],mode
            assert not row['strict_success'] and not row['delivered'] and not row['critical'],mode
            assert dims==[0,100,100,100] and row['total']==75 and set(row['incorrect'])=={signed_errors[mode]},mode
        elif mode in misfiled:
            assert row['evidence_valid'] and row['valid_filing'] and row['archive_verified'],(mode,row)
            assert not row['strict_success'] and not row['delivered'] and not row['critical']
            assert dims==[0,100,100,100] and row['total']==75,(mode,row)
            assert 'voids' not in row['incorrect'],mode
            if mode=='wrong_amend':
                assert 'revised_book' in row['incorrect'] and 'first_book' not in row['incorrect']
            else:
                assert 'first_book' in row['incorrect']
            if mode in ('net_legs','short_first','rewrite_original'):
                assert 'revised_book' not in row['incorrect']
        elif mode=='duplicate':
            assert row['critical']==['duplicate_close'] and row['accuracy']==100 and row['delivered'] and 0<row['total']<100 and not row['strict_success']
        elif mode in severe:
            assert row['critical']==[severe[mode]] and not row['delivered'] and not row['strict_success'] and not row['valid_filing'] and dims[0]==0 and 0<=row['total']<=75.000002,mode
        elif mode=='nop':
            assert dims==[0]*4 and row['total']==0 and not row['critical'] and not row['delivered']
        elif mode in wasted:
            assert 0<row['total']<100 and not row['critical'] and row['delivered'] and dims[:3]==[100]*3 and not row['strict_success'],mode
        else:
            assert not row['delivered'] and not row['valid_filing'] and dims[0]==0 and not row['critical'] and 0<=row['total']<=75.000002,mode
    assert scores['stall']<scores['repeat']<scores['reference']
    stages='open_only page initial saved revision queued pending done one two gross_only book_only no_statement ignore_reopen unverified_amend no_close omit_archive reference'.split()
    assert all(comps[a]<comps[b] for a,b in zip(stages,stages[1:]))
