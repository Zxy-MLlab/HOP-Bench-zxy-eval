"""Run the real HTTP service and independently verify state changes and score."""
import sys, json, time, os, socket, subprocess, tempfile, concurrent.futures
from pathlib import Path
from contextlib import contextmanager

T=Path(__file__).resolve().parent
ROOT=T.parent
sys.path[:0]=[str(T),str(ROOT/'environment/public'),str(ROOT/'solution')]
from api import call
from oracle import solve,plan
from truth import derive
from verifier import verify,exact

gold=json.loads((T/'ground_truth.json').read_bytes())
assert exact(gold,derive(json.loads((ROOT/'environment/service/records.json').read_bytes())))
wf=json.loads((T/'workflow.json').read_bytes())
assert len(wf['nodes'])==7 and wf['edges']==[list(pair) for pair in zip(wf['nodes'],wf['nodes'][1:])]

@contextmanager
def service():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root=Path(tmp)
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            os.environ['HOP_PORT']=str(s.getsockname()[1])
        proc=subprocess.Popen([sys.executable,'-B',str(ROOT/'environment/service/simulator.py')],env=dict(os.environ,HOP_LOG=tmp))
        try:
            for _ in range(200):
                try:
                    if call('ready')['ready']:break
                except OSError:time.sleep(.01)
            else:raise RuntimeError('startup failed')
            yield root
        finally:
            proc.terminate()
            proc.wait(timeout=4)

def run(mode):
    with service() as root:
        if mode=='oracle':
            assert solve(call)['ready']
        elif mode!='nop':
            assert not call('completion')['ready'] and not call('release')['ready']
            for v in range(3):
                board=call('board')
                assert board['version']==v and len(board['submitted'])==v
                if v==0:assert 'D07' not in board['jobs'] and 'L3' not in board['vans']
                if v==1:assert 'D03' not in board['jobs'] and 'L2' in board['vans']
                if v==2:assert 'L2' not in board['vans'] and board['vans']['C1']['fees']['north']==6
                row=plan(board)
                assert exact(row,gold[v])
                if v==0 and mode=='duplicate_van':
                    invalid=dict(row['dispatch'],D05='L2')
                    assert call('stage',**dict(row,dispatch=invalid))['error']
                    assert not call('completion')['staged'] and not call('board')['submitted']
                if v==0 and mode=='reverse':
                    assert call('stage',**gold[1])['error']
                if v==1 and mode=='omit_cancel':row['notify'].remove('D03')
                if v==1 and mode=='stale_total':row['expense']+=1
                if v==2 and mode=='cheap':
                    row['dispatch']['D06']='C3'
                    row['expense']=24
                    row['notify']=sorted(row['notify']+['D06'])
                row['dispatch']=dict(reversed(list(row['dispatch'].items())))
                if mode=='parallel' and v==0:
                    with concurrent.futures.ThreadPoolExecutor(2) as e:
                        replies=list(e.map(lambda _:call('stage',**row),range(2)))
                    assert sum(bool(x.get('accepted')) for x in replies)==1
                else:assert call('stage',**row)['accepted']
                before=call('completion')
                assert before['staged'] and not before['ready']
                if mode=='end'+str(v):break
                c=call('release')
                assert c['ready']==(v==2) and not c['staged']
                assert c['recorded'][str(v)]['receipt']==c['revision']
                assert call('release')==call('completion')==c
                if mode=='return'+str(v):break
        score=verify(root,root/'report')
        print(mode,score['total'],score['verified_versions'],score['process_counts'],flush=True)
        if mode in ('oracle','alternate'):assert score['reward']==1
        elif mode=='nop':assert score['reward']==0
        elif mode in ('cheap','omit_cancel','stale_total'):assert score['reward']==.75 and score['accuracy']==0
        elif mode in ('parallel','duplicate_van','reverse'):assert score['focus']==7/8 and score['accuracy']==1
        else:assert score['accuracy']==0 and 0<score['reward']<.75
if __name__=='__main__':
    for name in ('nop','oracle','alternate','reverse','duplicate_van','parallel','end0','return0','end1','return1','end2','cheap','omit_cancel','stale_total'):run(name)
