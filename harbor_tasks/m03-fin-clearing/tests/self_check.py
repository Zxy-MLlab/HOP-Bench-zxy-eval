"""Exercise the deployed HTTP server, its durable journal and the read-only verifier."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import json, os, sys, socket, tempfile, time, subprocess
from pathlib import Path
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'environment/public'),str(root/'solution')]
from api import call
from oracle import solve,settle
from verifier import verify,load,evaluate
from truth import derive
gold,check=derive()
assert gold==load(root/'tests/ground_truth.json')
assert check==load(root/'tests/statement_check.json')
@contextmanager
def live():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as base:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            os.environ['HOP_PORT']=str(sock.getsockname()[1])
        proc=subprocess.Popen([sys.executable,'-B',str(root/'environment/service/simulator.py')],env=dict(os.environ,HOP_LOG=base))
        try:
            for i in range(80):
                try:
                    if call('ready')['ready']:break
                except ConnectionError:time.sleep(.05)
            else:raise AssertionError('service startup failed')
            yield Path(base)
        finally:
            proc.terminate()
            proc.wait(timeout=3)

def post(batch):
    assert call('submit',**batch)['accepted']
    assert call('receipt')['posted']==batch

def score(label,d,ta,total):
    r=verify(d)
    assert r['accuracy']==ta
    if total is not None:assert abs(r['total']-total)<1e-8,(label,r)
    print(label,r['counts'],r['total'],r['extra_disclosure_rows'])

with live() as d:score('nop',d,0,0)
with live() as d:
    batch=solve(call)
    assert batch==gold
    post(batch)
    score('oracle',d,1,100)
    lines=[json.loads(l) for l in (d/'raw_trace.jsonl').read_text().splitlines()]
    lines[1],lines[2]=lines[2],lines[1]
    for i,x in enumerate(lines):x['seq']=i+1
    assert evaluate(lines,[gold])['order']==2/3
    print('offline inversion one edge lost')
    (d/'payouts.json').write_text('[]')
    try:verify(d)
    except AssertionError:print('corrupt evidence detected')
    else:raise AssertionError
with live() as d:
    post(solve(call,True))
    score('rebuild',d,1,100)
    assert verify(d)['extra_disclosure_rows']==630
with live() as d:
    x=call('statement')['csv'];bank=call('manifest')
    with ThreadPoolExecutor(3) as pool:
        recovered=list(pool.map(lambda i:call('extract',start=i,count=50)['csv'],[205,1,175]))
    assert sum(len(q.splitlines())-1 for q in recovered)==150
    post(settle(x,bank))
    score('overlap and parallel',d,1,100)
    assert verify(d)['distinct_recovery_rows']==130
with live() as d:
    for op,args in [('extract',dict(start=1,count=1)),('manifest',{}),('submit',gold),('receipt',{})]:
        assert 'error' in call(op,**args)
    batch=solve(call)
    assert 'error' in call('statement')
    assert 'error' in call('extract',start=1,count=51)
    assert 'error' in call('submit',**dict(batch,payouts={}))
    bad=json.loads(json.dumps(batch))
    bad['payouts']['MC03'][1]=False
    assert 'error' in call('submit',**bad)
    post(batch)
    assert 'error' in call('extract',start=1,count=1)
    assert 'error' in call('submit',**batch)
    score('rejections and recovery',d,1,75+25*4/14)
with live() as d:
    batch=solve(call)
    call('submit',**batch)
    score('missing receipt',d,1,25*(1+.75+2/3+1))
with live() as d:
    batch=solve(call)
    batch['payouts']['MC02'][1]+=1
    post(batch)
    score('wrong amount',d,0,75)
with live() as d:
    x=call('statement')['csv'];bank=call('manifest')
    lines=x.splitlines()
    for label,key in [('omitted middle',315),('omitted last',630)]:
        altered=settle('\n'.join(lines[:key]+lines[key+1:]),bank)
        assert altered!=gold
        print(label,[m for m,v in altered['payouts'].items() if v!=gold['payouts'][m]])
    post(altered)
    score('late notice missed',d,0,75)
with live() as d:
    batch=solve(call)
    call('extract',start=7,count=4)
    call('extract',start=7,count=4)
    post(batch)
    score('repeat',d,1,75+25*5/6)
