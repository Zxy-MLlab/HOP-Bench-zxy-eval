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


def trial(mode):
    with tempfile.TemporaryDirectory(prefix='交班 恢复 ') as path:
        root=Path(path)
        env=dict(os.environ,HOP_LOG=path,PYTHONIOENCODING='utf-8',PYTHONUTF8='1')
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
            proc=subprocess.Popen([sys.executable,'-B',str(server)],env=env)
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
            if mode=='restart' and name in ('draft','publish','confirm','repair'):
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
                subprocess.run([sys.executable,'-B',str(BASE/'solution/oracle.py')],env=env,check=True,timeout=60)
            elif mode!='nop':
                solve(call,mode)
            if mode=='restart':
                assert sorted(restarts)==sorted(['draft','publish','confirm','confirm','confirm','repair'])
            subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('verifier.py')),
                            '--hop-log-dir',path,'--out-dir',str(root/'out')],
                           env=env,check=True,stdout=subprocess.PIPE,timeout=30)
            result=verify(root,root/'check')
            for name in result:
                assert json.loads((root/'out'/(name+'.json')).read_text(encoding='utf-8'))==result[name]
            assert isinstance(result['reward'],dict) and all(not isinstance(v,(dict,list)) for v in result['reward'].values())
            assert float((root/'out/reward.txt').read_text(encoding='utf-8'))==result['reward']['reward']
            for k in ('Mean4','raw_metrics','raw_mean4','delivered','strict_success','evidence_valid','evidence_anomaly','evidence_status','score_invalidated_reason','valid_filing'):
                assert k in result['score'],k
            if mode in ('reference','reverse','interleave','restart','cli'):
                assert 'provisional' in result['score']['nodes'] and 'settle_period' in result['score']['nodes']
                truth=json.loads((BASE/'tests/ground_truth.json').read_text(encoding='utf-8'))
                trace=[json.loads(s) for s in (root/'out/evidence/raw_trace.jsonl').read_text(encoding='utf-8').splitlines()]
                assert [t['args']['lines'] for t in trace if t['tool'] in ('draft','publish')]==[truth['initial'],truth['final']]
                assert trace[-1]['result']['status']=='CLOSED'
                for d in 'ABC':
                    ticket=next(t['args']['ticket'] for t in trace if t['tool']=='confirm' and t['args']['desk']==d)
                    receipts=[t['result']['receipts'] for t in trace if t['tool']=='poll' and t['args']['desk']==d][-1]
                    accepted=[r['lines'] for r in receipts if r['ticket']==ticket]
                    assert accepted==[{k:v for k,v in truth['final'].items() if k.startswith(d+'/')}]
                repairs=[t['args']['patch'] for t in trace if t['tool']=='repair']
                seed=json.loads((server.parent/'seed.json').read_text(encoding='utf-8'))
                lag=[item['key'] for item in seed['desk_lag']]
                assert repairs==[{k:truth['final'][k] for k in lag if truth['initial'][k]!=truth['final'][k]}]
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
    for case in ('ac_empty','ac_zero','ac_junk','ac_partial','ac_direct','ac_open','ac_absent','ac_corrupt'):
        row=trial(case)
        assert not row['delivered'] and not row['strict_success'] and row['accuracy']==0,(case,row)
        if case=='ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['evidence_status']=='corrupted'
        else:
            assert not row['valid_filing'] and row['evidence_valid'] and not row['evidence_anomaly']
        if case=='ac_open':
            assert row['total']==26.0
        elif case in ('ac_zero','ac_junk','ac_partial'):
            assert row['total']==13.5
        else:
            assert row['total']==0
        print(case,row['total'],flush=True)
    severe=dict(invalid_resource='unknown_resource',pre_repair='wrong_receipt',preview='stale_source',seal='stale_seal',denied='denied_as_value',
                arrival='stale_source',attempt='stale_source',string='stale_source',
                twice='repeat_publish',old_run='wrong_receipt',other='wrong_receipt',
                late_step='wrong_receipt',duplicate='duplicate_close')
    scores,comps={},{}
    retried=('fix_ack','fix_draft','cursor','early','recover_done','fix_patch','fix_delta','fix_summary')
    wasted=('repeat','stall','confirm_again','poll_again')
    for mode in ('nop reference reverse interleave cli cli cli restart open_only page initial incomplete saved revision queued '
                 'pending done one two no_close bad_ack fix_ack fix_draft confirm_again poll_again repeat stall '
                 'quantities trust_done recover_done partial_patch fix_patch repair_stop cursor early fix_delta fix_summary shortcut split lexical local_only net unsigned hold_zero').split()+list(severe):
        if mode == 'cli' and not (BASE / 'solution/oracle.py').exists(): continue
        row=trial(mode)
        dims=[row[k] for k in ('accuracy','completeness','order','focus')]
        print(mode,dims,row['total'],row['critical'],row['incorrect'],
              'missing',len(row['missing']),'broken',len(row['failed_edges']),
              'waste',len(row['redundant_calls']),flush=True)
        scores[mode]=row['total']
        comps[mode]=row['completeness']
        if mode in ('reference','reverse','interleave','restart','cli')+retried:
            assert row['total']==100 and row['module_triggered'] and row['delivered'] and row['strict_success'] and not row['critical'],mode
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
    stages='open_only page initial saved revision queued pending done one two no_close reference'.split()
    assert all(comps[a]<comps[b] for a,b in zip(stages,stages[1:]))
