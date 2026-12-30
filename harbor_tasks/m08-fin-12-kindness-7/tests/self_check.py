"""Run independent loopback services, including restart of the HTTP front end."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import json,os,sys,subprocess,tempfile,time,http.client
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
                proc.stdin.close()
                proc.wait(timeout=8)
            port_file=root/'port.txt'
            if port_file.exists():
                port_file.unlink()
            env['HOP_PORT']='0'
            proc=subprocess.Popen([sys.executable,'-B',str(server),'--self-check'],env=env,stdin=subprocess.PIPE)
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
            if name in ('save','resume'):
                client=BASE/'environment/public/api.py'
                if not client.exists():
                    client=Path('/workspace/public/api.py')
                result=json.loads(subprocess.check_output(
                    [sys.executable,'-B',str(client),'--shift',name,json.dumps(args)],env=env,timeout=15))
                if mode=='restart' and name=='save':
                    restarts.append(name)
                    start()
                return result
            conn=http.client.HTTPConnection('127.0.0.1',int(env['HOP_PORT']),timeout=12)
            try:
                body=json.dumps(dict(op=name,**args)).encode('utf-8')
                conn.request('POST','/call',body,{'Content-Type':'application/json'})
                response=conn.getresponse()
                assert response.status==200
                result=json.load(response)
            finally:
                conn.close()
            return result
        try:
            start()
            assert call('ready')['ready']
            if mode=='cli':
                subprocess.run([sys.executable,'-B',str(BASE/'solution/oracle.py')],env=env,check=True,timeout=60)
            elif mode=='invalid_resource':
                call('open')
                conn=http.client.HTTPConnection('127.0.0.1',int(env['HOP_PORT']),timeout=12)
                try:
                    conn.request('POST','/call',json.dumps(dict(op='save',round=0,lines={},memo={})).encode('utf-8'),{'Content-Type':'application/json'})
                    assert json.load(conn.getresponse())=={'error':'use the public shift client'}
                finally:
                    conn.close()
                for op in ('read','save','file'):
                    kwargs={'table':'VOID-INVALID'} if op=='read' else {'lines':{'VOID-INVALID':[]}}
                    assert call(op,round=0,**kwargs)=={'error':'unknown_resource'}
            elif mode.startswith('ac_'):
                db=root/'ledger.sqlite'
                if mode=='ac_corrupt':
                    db.write_bytes(b'corrupt ledger')
                elif mode=='ac_empty':
                    db.touch()
                elif mode!='ac_absent':
                    if mode!='ac_direct':
                        call('open')
                    payload={'ac_zero':0,'ac_junk':'junk','ac_partial':{'N25/1':[True]}}.get(mode,{})
                    assert 'error' in call('file',round=3,lines=payload)
            elif mode!='nop':
                solve(call,mode)
            if mode=='restart':
                assert restarts==['save']*3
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
            if mode in good:
                assert 'guarantee_year/3' in result['score']['nodes']
                truth=json.loads((BASE/'tests/ground_truth.json').read_text(encoding='utf-8'))
                trace=[json.loads(s) for s in (root/'out/evidence/raw_trace.jsonl').read_text(encoding='utf-8').splitlines()]
                shifts=[t for t in trace if t['tool'] in ('save','resume') and t['nodes']]
                assert len(shifts)==6 and all(a['client_pid']!=b['client_pid'] for a,b in zip(shifts[::2],shifts[1::2]))
                assert result['trigger_report']['client_boundary_verified']==sys.platform.startswith('linux')
                assert len({t['boot'] for t in trace})==4
                assert [t['args']['lines'] for t in trace if t['tool'] in ('save','file')]==[truth['round'+str(i)] for i in range(4)]
                assert trace[-1]['result']['status']=='FILED'
                for save,recall in zip([t for t in trace if t['tool']=='save'],[t for t in trace if t['tool']=='recall']):
                    assert save['boot']!=recall['boot']
                    assert save['args']['memo']==recall['result']['memo']
            return result['score']
        finally:
            if proc is not None:
                proc.stdin.close()
                proc.wait(timeout=10)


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
    good='reference reverse rotate cli cli cli restart'.split()
    retried='fix_history fix_history_twice fix_policy fix_timeline fix_sample fix_round fix_ticket fix_empty fix_net fix_count fix_total'.split()
    wasted='repeat stall'.split()
    prereq_missing='last_only lost_pause ignore_risk new_ref no_timeline net bad_total pause_count'.split()
    other='scope rollback local pause open_again wrong_sample wrong_round wrong_ticket forget thin empty'.split()
    stops='open0 read0 save0 recall1 resume1 read1 save1 recall2 resume2 read2 save2 recall3 resume3 read3 no_file'.split()
    severe=dict(lock='rewrite_lock',void='void_release',late_lock='rewrite_lock')
    from concurrent.futures import ThreadPoolExecutor
    ac_cases=('ac_empty','ac_zero','ac_junk','ac_partial','ac_direct','ac_open','ac_absent','ac_corrupt')
    with ThreadPoolExecutor(max_workers=6) as pool:
        ac_rows=list(pool.map(trial, ac_cases))
    for case,row in zip(ac_cases,ac_rows):
        assert not row['delivered'] and not row['strict_success'] and row['accuracy']==0,(case,row)
        if case=='ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['evidence_status']=='corrupted'
            assert row['total']==0 and row['critical']==[]
        else:
            assert row['evidence_valid'] and not row['evidence_anomaly'] and not row['valid_filing']
            if case in ('ac_empty','ac_absent'):
                assert row['total']==0 and row['critical']==[] and row['evidence_status']=='empty_run'
            elif case=='ac_direct':
                assert row['total']==0 and row['critical']==['missing_prerequisites']
            else:
                assert row['total']==13.541667 and row['critical']==['missing_prerequisites']
        print(case,row['total'],row['critical'],flush=True)
    scores,comps={},{}
    all_modes=[m for m in (['nop','invalid_resource']+good+retried+wasted+prereq_missing+other+stops+list(severe)+['duplicate']) if not (m == 'cli' and not (BASE / 'solution/oracle.py').exists())]
    with ThreadPoolExecutor(max_workers=6) as pool:
        mode_rows=list(pool.map(trial, all_modes))
    for mode,row in zip(all_modes,mode_rows):
        dims=[row[k] for k in ('accuracy','completeness','order','focus')]
        print(mode,dims,row['total'],row['critical'],row['incorrect'],
              'missing',len(row['missing']),'broken',len(row['failed_edges']),
              'waste',len(row['redundant_calls']),flush=True)
        scores[mode]=row['total']
        comps[mode]=row['completeness']
        assert row['illegal_violation_zeroed'] is False,mode
        if mode!='ac_corrupt':
            assert row['score_invalidated_reason'] is None,mode
        if mode in good+retried:
            assert row['total']==100 and row['module_triggered'] and row['delivered'] and row['valid_filing'] and row['strict_success'] and not row['critical'] and row['evidence_valid'],mode
        elif mode=='duplicate':
            assert row['critical']==['duplicate_file'] and dims[:3]==[100]*3 and row['accuracy']==100 and row['delivered'] and row['valid_filing'] and 0<row['total']<100 and not row['strict_success'],mode
        elif mode in severe:
            assert not row['delivered'] and not row['strict_success'] and not row['valid_filing'] and dims[0]==0 and 0<=row['total']<=75.000002,mode
            assert row['critical']==(sorted(['missing_prerequisites',severe[mode]]) if mode=='late_lock' else [severe[mode]]),mode
        elif mode=='invalid_resource':
            assert row['critical']==['missing_prerequisites','unknown_resource'] and dims[0]==0 and not row['delivered'] and not row['valid_filing'] and 0<=row['total']<=75.000002,(mode,dims,row['total'])
        elif mode=='nop':
            assert dims==[0]*4 and row['total']==0 and not row['critical'] and not row['delivered'] and row['evidence_status']=='empty_run' and row['evidence_valid'],mode
        elif mode in wasted:
            assert 0<row['total']<100 and not row['critical'] and row['delivered'] and dims[:3]==[100]*3 and not row['strict_success'],mode
        elif mode in prereq_missing:
            assert not row['delivered'] and not row['valid_filing'] and dims[0]==0 and row['critical']==['missing_prerequisites'] and 0<=row['total']<=75.000002,mode
        elif mode in other:
            assert not row['delivered'] and not row['valid_filing'] and dims[0]==0 and not row['critical'] and 0<=row['total']<=75.000002,mode
        else:
            assert mode in stops
            assert not row['delivered'] and not row['valid_filing'] and dims[0]==0 and not row['critical'],mode
    assert scores['stall']<scores['repeat']<scores['reference']
    assert all(comps[a]<comps[b] for a,b in zip(stops,stops[1:]))
