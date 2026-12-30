"""Bank export and irrevocable payout service. SQLite serializes cutover and journal."""
import json,sqlite3,os,hashlib
from pathlib import Path
from http.server import HTTPServer,BaseHTTPRequestHandler
from feed import HEADER,feed,MERCHANTS,mandates

L=Path(os.getenv('HOP_LOG','/logs/hop'))
L.mkdir(parents=True,exist_ok=True)
db=sqlite3.connect(L/'bank.sqlite')
db.executescript("""
CREATE TABLE IF NOT EXISTS notices(seq INTEGER PRIMARY KEY, line TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log(seq INTEGER PRIMARY KEY, row TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS releases(cycle TEXT PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exported(id INTEGER PRIMARY KEY,token TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS copies(seq INTEGER PRIMARY KEY,uses INTEGER NOT NULL);
""")
with db:
    db.executemany('insert or ignore into notices values(?,?)',[(r[0],','.join(map(str,r))) for r in feed()])
def rows(first=1,last=10**6):
    return [s[0] for s in db.execute('select line from notices where seq between ? and ? order by seq',(first,last))]
def csv(lines):return HEADER+'\n'+'\n'.join(lines)+'\n'
def digest(s):return hashlib.sha256(s.encode()).hexdigest()
def pack(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
N=db.execute('select count(*) from notices').fetchone()[0]
CYCLE='ACQUIRING-20260618'
def export():
    trace=[s[0] for s in db.execute('select row from log order by seq')]
    result=[json.loads(s[0]) for s in db.execute('select body from releases')]
    for name,data in [('raw_trace.jsonl',''.join(s+'\n' for s in trace)),('payouts.json',pack(result))]:
        dest=L/name
        tmp=dest.with_suffix('.new')
        tmp.write_text(data)
        tmp.replace(dest)
export()

def handle(op,a):
    def fail(error):return {'error':error}
    batch=db.execute('select token from exported where id=1').fetchone()
    release=db.execute('select body from releases').fetchone()
    if op=='statement':
        if a:return fail('no arguments')
        if batch:return fail('export already issued; use extract for missing ranges')
        text=csv(rows())
        db.execute('insert into exported values(1,?)',(digest(text),))
        return {'csv':text}
    if op=='extract':
        if not batch or release:return fail('restricted outside active reconciliation')
        i,n=a.get('start'),a.get('count')
        if set(a)!={'start','count'} or type(i)!=int or type(n)!=int or not (1<=i<=N and 1<=n<=50):
            return fail('1-based start and count 1..50 required')
        lines=rows(i,i+n-1)
        db.executemany('insert into copies values(?,1) on conflict(seq) do update set uses=uses+1',[(q,) for q in range(i,i+len(lines))])
        return {'csv':csv(lines)}
    if op=='manifest' and not a:
        if not batch:return fail('requires export')
        return dict(cycle=CYCLE,sha256=batch[0],rows=N,merchants=MERCHANTS,reserves=mandates())
    if op=='submit':
        if not batch:return fail('no active cycle')
        if release:return fail('already released')
        if a.get('cycle')!=CYCLE or a.get('sha256')!=batch[0]:return fail('wrong source binding')
        report=a.get('payouts')
        if set(a)!={'cycle','sha256','payouts'} or not isinstance(report,dict) or set(report)!=set(MERCHANTS):
            return fail('invalid batch schema')
        for key,v in report.items():
            if not isinstance(v,list) or len(v)!=3 or any(type(c)!=int for c in v):
                return fail('invalid numeric schema')
        db.execute('insert into releases values(?,?)',(CYCLE,pack(a)))
        return dict(accepted=True,receipt=digest(pack(a)))
    if op=='receipt' and not a:
        if not release:return fail('not released')
        return dict(count=1,receipt=digest(release[0]),posted=json.loads(release[0]))
    return fail('unknown operation or invalid fields')

def call(op,a):
    if op=='ready':return {'ready':True}
    with db:
        seq=db.execute('select count(*)+1 from log').fetchone()[0]
        answer=handle(op,a)
        snap=answer
        if 'csv' in answer:
            text=answer['csv']
            snap=dict(bytes=len(text.encode()),sha256=digest(text),rows=text.count('\n')-1)
        prior={n for s, in db.execute('select row from log') for n in json.loads(s)['nodes']}
        nodes=[op] if 'error' not in answer and op in ('statement','manifest','submit','receipt') and op not in prior else []
        item=dict(seq=seq,tool=op,args=a,result=snap,nodes=nodes,violations=[answer['error']] if 'error' in answer else [])
        db.execute('insert into log values(?,?)',(seq,pack(item)))
    export()
    return answer

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def do_POST(self):
        try:
            n=int(self.headers['Content-Length'])
            if self.path!='/call' or not 0<n<=65536:raise ValueError
            a=json.loads(self.rfile.read(n))
            if not isinstance(a,dict):raise ValueError
            pack(a)
            op=a.pop('op')
            if not isinstance(op,str):raise ValueError
            b=pack(call(op,a)).encode()
        except (KeyError,ValueError,TypeError,RecursionError,OverflowError):
            b=b'{"error":"invalid request"}'
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(b)))
        self.end_headers()
        self.wfile.write(b)
if __name__=='__main__':
    HTTPServer(('127.0.0.1',int(os.getenv('HOP_PORT','8765'))),Handler).serve_forever()
