"""Every run starts a new service and uses its loopback HTTP endpoint."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import http.client,json,os,sys,subprocess,tempfile,time
from pathlib import Path
from verifier import verify, weighted_total, valid_report, load
from probe import solve

BASE=Path(__file__).resolve().parents[1]
server=BASE/'environment/service/simulator.py'
if not server.exists():
    server=Path('/opt/hop/service/simulator.py')

def trial(mode):
    with tempfile.TemporaryDirectory(prefix='长卷 复核 ') as path:
        root = Path(path)
        env = dict(os.environ, HOP_PORT='0', HOP_LOG=path, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
        proc = subprocess.Popen([sys.executable, '-B', str(server)], env=env)
        try:
            # Ask the OS to allocate a free private port without a bind/rebind race.
            deadline = time.monotonic() + 15
            port_file = root / 'port.txt'
            while True:
                if proc.poll() is not None:
                    raise RuntimeError('service failed')
                if time.monotonic() > deadline:
                    raise TimeoutError('service not listening')
                if port_file.exists():
                    port = port_file.read_text(encoding='ascii').strip()
                    if port.isdecimal():
                        break
                time.sleep(.02)
            env['HOP_PORT'] = port

            def call(name, **args):
                conn = http.client.HTTPConnection('127.0.0.1', int(port), timeout=12)
                try:
                    body = json.dumps(dict(op=name, **args)).encode('utf-8')
                    conn.request('POST', '/call', body, {'Content-Type': 'application/json'})
                    reply = conn.getresponse()
                    if reply.status != 200:
                        raise RuntimeError(reply.status)
                    return json.load(reply)
                finally:
                    conn.close()

            assert call('ready')['ready']
            if mode=='invalid_resource':
                call('open')
                assert call('read', volume='VOID-INVALID').get('error')=='unknown_resource'
                mode='reference'
            if mode.startswith('ac_'):
                truth=load('ground_truth')
                if mode=='ac_open':
                    call('open')
                elif mode not in ('ac_direct','ac_absent'):
                    solve(call,'no_finish')
                if mode in ('ac_direct','ac_open'):
                    call('finish',items=truth['items3'],groups=truth['groups3'],
                         receipts={g:'C0-'+g for g in truth['proof']},
                         stamps={'V'+str(i):'D0-V'+str(i) for i in range(1,9)})
                elif mode=='ac_empty':
                    assert 'error' in call('finish')
                elif mode=='ac_zero':
                    assert 'error' in call('finish',items=0,groups=0,receipts=0,stamps=0)
                elif mode=='ac_junk':
                    assert 'error' in call('finish',items={'invalid':1},groups={'invalid':1},
                                           receipts={'invalid':1},stamps={'invalid':1})
                elif mode=='ac_partial':
                    first=next(iter(truth['items3']))
                    assert 'error' in call('finish',items={first:truth['items3'][first]})
                elif mode=='ac_corrupt':
                    with (root/'raw_trace.jsonl').open('a',encoding='utf-8') as f:
                        f.write('{"seq":')
            elif mode=='cli':
                response=subprocess.check_output([sys.executable,'-B',str(BASE/'environment/public/api.py'),'ready'],env=env,encoding='utf-8')
                assert json.loads(response)['ready']
                subprocess.run([sys.executable, '-B', str(BASE/'solution/oracle.py')],check=True,env=env)
            elif mode!='nop':
                solve(call,mode)
            subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('verifier.py')),
                            '--hop-log-dir',path,'--out-dir',str(root/'out')],
                           env=env,check=True,stdout=subprocess.PIPE,timeout=30)
            result=verify(root,root/'check')
            for name in result:
                assert json.loads((root/'out'/(name+'.json')).read_text(encoding='utf-8'))==result[name]
            assert float((root/'out/reward.txt').read_text(encoding='utf-8'))==result['reward']['reward']
            assert all(not isinstance(v,(dict,list)) for v in result['reward'].values())
            assert result['trigger_report']['native_harness_verified'] is False
            return result['score']
        finally:
            proc.terminate()
            proc.wait(timeout=8)


if __name__=='__main__':
    truth,wf=load('ground_truth'),load('workflow')
    bad_bool=dict(items={k:[True,0,0] for k in truth['items3']},groups=truth['groups3'],
                  receipts=dict.fromkeys(truth['proof'],'R'),stamps={'V'+str(i):'S'+str(i) for i in range(1,9)})
    assert not valid_report(truth,bad_bool,wf)
    for acc in (0, 100):
        assert weighted_total({'accuracy': acc, 'completeness': 100, 'order': 100, 'focus': 100}, True, [], True) == round((acc + 300) / 4, 6)
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100}, False, [], False) == 65.0
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100}, False, [], True) == 65.0
    assert weighted_total({'accuracy': 100, 'completeness': 100, 'order': 100, 'focus': 100}, True, ['unknown_resource'], True) == 100.0
    invalid=trial('invalid_resource')
    assert 'unknown_resource' in invalid['critical'] and 0<invalid['total']<100 and not invalid['strict_success'] and invalid['illegal_violation_zeroed'] is False
    print('invalid_resource',invalid['total'])
    for case in ('ac_empty','ac_zero','ac_junk','ac_partial','ac_direct','ac_open','ac_absent','ac_corrupt'):
        row=trial(case)
        assert not row['delivered'] and not row['strict_success'] and row['accuracy']==0,(case,row)
        if case in ('ac_direct','ac_open'):
            assert 'missing_prerequisites' in row['critical'],(case,row)
        elif case=='ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['evidence_status']=='corrupted',(case,row)
        else:
            assert not row['valid_filing'] and row['accuracy']==0,(case,row)
        print(case,row['total'])
    scores={}
    repaired={'reread','full_scan','repair','repair_rollup','repair_exception','fix_final','bad_stamps'}
    for mode in ('nop reference reverse anchor excerpt cli cli cli open_only no_snapshot early '
                 'forget_note omit_exception repair_exception no_letter one_letter no_finish skip_group replace_all no_proof bad_change blind late_source '
                 'bad_receipts stale bad_stamps repair repair_rollup fix_final reread full_scan partial short_key '
                 'arrival ignore_void draft v1 global new_only no_fix no_restore unit excluded '
                 'shortcut secondary cascade duplicate').split():
        if mode == 'cli' and not (BASE / 'solution/oracle.py').exists(): continue
        row=trial(mode)
        dims=[row[k] for k in ('accuracy','completeness','order','focus')]
        print(mode,dims,row['total'],row['critical'],{k:len(v) for k,v in row['incorrect'].items()},
              'missing',len(row['missing']),'broken',len(row['failed_edges']),
              'waste',len(row['redundant_calls']),flush=True)
        scores[mode]=row['total']
        if row['accuracy']<100:
            assert row['total']<=75.0+0.000002,(mode,row)
        if mode in ('reference','reverse','anchor','excerpt','cli'):
            assert row['total']==100 and row['module_triggered'] and row['strict_success'],row
        elif mode=='duplicate':
            assert row['critical']==['duplicate_finish'] and row['accuracy']==100 and 0<row['total']<100 and not row['strict_success']
        elif mode=='nop':
            assert dims==[0]*4 and row['total']==0 and not row['critical']
        elif mode in repaired:
            assert 0<row['total']<=100 and dims[:3]==[100]*3 and row['delivered'] and not row['critical'],mode
        else:
            assert not row['delivered'] and not row['critical'] and dims[0]==0 and 0<=row['total']<=75.0+0.000002,mode
    assert scores['full_scan']<scores['reread']<100
