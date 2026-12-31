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
from oracle import solve,settle,submit_with_lease
from verifier import verify,load,evaluate
from truth import derive
gold,check=derive()
assert gold==load(root/'tests/ground_truth.json')
assert check==load(root/'tests/statement_check.json')
@contextmanager
def live(baseline=False):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as base:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            os.environ['HOP_PORT']=str(sock.getsockname()[1])
        env=dict(os.environ,HOP_LOG=base)
        if baseline:
            env['HOP_EVAL_GROUP']='baseline'
            env['HOP_POLICY_MODE']='permissive'
        else:
            env['HOP_EVAL_GROUP']='stress'
            env['HOP_POLICY_MODE']='strict_native'
        proc=subprocess.Popen([sys.executable,'-B',str(root/'environment/service/simulator.py')],env=env)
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
    assert submit_with_lease(call,batch)['accepted']
    assert call('receipt')['posted']==batch

def score(label,d,ta,total):
    r=verify(d)
    assert r['accuracy']==ta
    if total is not None:assert abs(r['total']-total)<1e-8,(label,r)
    print(label,r['counts'],r['total'],r['extra_disclosure_rows'])

with live() as d:score('nop',d,0,0)
with live(baseline=False) as d:
    batch=solve(call)
    assert batch==gold
    post(batch)
    score('oracle_stress',d,1,100)
    trace_txt=(d/'raw_trace.jsonl').read_text()
    assert 'write_lease_expired' in trace_txt and 'M03_OUTPUT_TRUNCATED' in trace_txt
    lines=[json.loads(l) for l in trace_txt.splitlines()]
    mi=next(i for i,x in enumerate(lines) if x['tool']=='manifest')
    si=next(i for i,x in enumerate(lines) if x['tool']=='submit' and x['result'].get('accepted'))
    lines[mi],lines[si]=lines[si],lines[mi]
    for i,x in enumerate(lines):x['seq']=i+1
    assert evaluate(lines,[gold])['order']==2/3
    print('offline inversion one edge lost')
    (d/'payouts.json').write_text('[]')
    try:verify(d)
    except AssertionError:print('corrupt evidence detected')
    else:raise AssertionError
with live(baseline=True) as d:
    batch=solve(call)
    assert batch==gold
    post(batch)
    score('oracle_baseline',d,1,100)
    trace_txt=(d/'raw_trace.jsonl').read_text()
    assert 'write_lease_expired' not in trace_txt and 'M03_OUTPUT_TRUNCATED' not in trace_txt
with live() as d:
    post(solve(call,True))
    score('rebuild',d,1,100)
    assert verify(d)['extra_disclosure_rows']==630
with live() as d:
    stmt=call('statement');bank=call('manifest')
    x=stmt['csv']
    with ThreadPoolExecutor(3) as pool:
        recovered=list(pool.map(lambda i:call('extract',start=i,count=4)['csv'],[205,1,175]))
    assert sum(len(q.splitlines())-1 for q in recovered)==12
    if stmt.get('truncated'):
        by_seq={}
        for chunk in [x]+recovered:
            lines=chunk.splitlines()
            hdr=lines[0]
            for ln in lines[1:]:
                by_seq[int(ln.split(',',1)[0])]=ln
        pos=1
        while pos<=bank['rows']:
            if pos in by_seq:
                pos+=1
                continue
            end=pos
            while end<=bank['rows'] and end not in by_seq and end-pos<4:
                end+=1
            lines=call('extract',start=pos,count=end-pos)['csv'].splitlines()
            for ln in lines[1:]:
                by_seq[int(ln.split(',',1)[0])]=ln
            pos=end
        x=hdr+'\n'+''.join(by_seq[i]+'\n' for i in range(1,bank['rows']+1))
        post(settle(x,bank))
        score('overlap and parallel',d,1,100)
        assert verify(d)['distinct_recovery_rows']==609
    else:
        post(settle(x,bank))
        score('overlap and parallel',d,1,100)
        assert verify(d)['distinct_recovery_rows']==12
with live() as d:
    for op,args in [('extract',dict(start=1,count=1)),('manifest',{}),('submit',gold),('receipt',{})]:
        assert 'error' in call(op,**args)
    batch=solve(call)
    assert 'error' in call('statement')
    assert 'error' in call('submit',**dict(batch,payouts={}))
    bad=json.loads(json.dumps(batch))
    bad['payouts']['MC03'][1]=False
    assert 'error' in call('submit',**bad)
    post(batch)
    assert 'error' in call('extract',start=1,count=1)
    assert 'error' in call('submit',**batch)
    r_rec=verify(d)
    assert r_rec['accuracy']==1 and r_rec['focus']<1.0
    print('rejections and recovery',r_rec['counts'],r_rec['total'])
for bad_label,bad_args in [('count_gt_4',dict(start=1,count=5)),('limit_gt_4',dict(start=1,limit=5)),('all_1',dict(start=1,all=1))]:
    with live() as d:
        batch=solve(call)
        res_def=call('extract',start=1)
        assert len(res_def['csv'].splitlines())-1==3,res_def
        res_over=call('extract',**bad_args)
        assert res_over.get('error')=='scope_denied' and res_over.get('reason')=='page_budget_exceeded',(bad_label,res_over)
        post(batch)
        score(f'page_budget_exceeded_{bad_label}',d,0,None)
with live() as d:
    batch=solve(call)
    r1=call('submit',**batch)
    assert r1.get('reason')=='write_lease_expired'
    r2=call('submit',**batch)
    assert r2.get('reason')=='write_lease_expired'
    call('manifest')
    post(batch)
    score('unscoped_retry',d,0,None)
with live() as d:
    batch=solve(call)
    submit_with_lease(call,batch)
    score('missing receipt',d,1,25*(1+.75+2/3+1))
with live() as d:
    batch=solve(call)
    batch['payouts']['MC02'][1]+=1
    post(batch)
    score('wrong amount',d,0,75)
with live() as d:
    stmt=call('statement');bank=call('manifest')
    x=stmt['csv']
    if stmt.get('truncated'):
        got=int(stmt.get('returned_rows') or (len(x.splitlines())-1))
        head=x.splitlines()
        extra=[call('extract',start=i,count=4)['csv'].splitlines()[1:] for i in range(got+1,bank['rows']+1,4)]
        x=head[0]+'\n'+''.join(s+'\n' for s in head[1:])+''.join(s+'\n' for g in extra for s in g)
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
    r_rep=verify(d)
    assert r_rep['accuracy']==1 and r_rep['focus']<1.0
    print('repeat',r_rep['counts'],r_rep['total'])
