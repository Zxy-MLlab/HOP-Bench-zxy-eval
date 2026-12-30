"""Serial dispatch transactions. Parent custody is separate from staging."""
import os, json, sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("HOP_LOG", "/logs/hop"))
ROOT.mkdir(exist_ok=True,parents=True)
DB = sqlite3.connect(ROOT/"desk.sqlite", isolation_level=None)
data = json.loads(Path(__file__).with_name("records.json").read_text())
pack = lambda x: json.dumps(x,sort_keys=True,ensure_ascii=True,separators=(",",":"),allow_nan=False)
DB.executescript("""
CREATE TABLE IF NOT EXISTS board (category TEXT, key TEXT, details TEXT, PRIMARY KEY(category,key));
CREATE TABLE IF NOT EXISTS manifest (version INTEGER PRIMARY KEY, packet TEXT, submitted_at INTEGER);
CREATE TABLE IF NOT EXISTS custody (version INTEGER PRIMARY KEY REFERENCES manifest, receipt INTEGER, recipient TEXT);
CREATE TABLE IF NOT EXISTS journal (seq INTEGER PRIMARY KEY, tool TEXT, args TEXT, result TEXT, nodes TEXT);
CREATE TABLE IF NOT EXISTS settings (version INTEGER, budget INTEGER, bulletin TEXT, opened INTEGER);
""")

def apply(category, updates):
    for k,v in updates.items():
        if v is None:
            DB.execute('DELETE FROM board WHERE category=? AND key=?',(category,k))
        else:
            DB.execute('INSERT OR REPLACE INTO board VALUES(?,?,?)',(category,k,pack(v)))

if not DB.execute('SELECT 1 FROM settings').fetchone():
    DB.execute('BEGIN IMMEDIATE')
    for c in ('jobs','vans'):
        apply(c,data[c])
    DB.execute('INSERT INTO settings VALUES(0,?,?,0)',(data['budget'],'New dispatch window.'))
    DB.execute('COMMIT')

def board():
    v,b,msg,_ = DB.execute('SELECT * FROM settings').fetchone()
    snapshot = dict(version=v,budget=b,bulletin=msg)
    for c in ('jobs','vans'):
        snapshot[c] = {k:json.loads(value) for k,value in DB.execute('SELECT key,details FROM board WHERE category=?',(c,))}
    snapshot['submitted'] = [json.loads(row[0]) for row in DB.execute('SELECT packet FROM manifest ORDER BY version')]
    return snapshot

def status(seq):
    version,_,msg,opened=DB.execute('SELECT * FROM settings').fetchone()
    custody={str(v):dict(recipient=name,receipt=r) for v,r,name in DB.execute('SELECT * FROM custody')}
    staged=bool(DB.execute('SELECT 1 FROM manifest WHERE version=?',(version,)).fetchone())
    ready=('2' in custody) if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0" else bool(custody)
    if ready:pending=[]
    elif staged:pending=['Dispatch staged. Parent handoff outstanding.']
    else:pending=[msg+f" Read hop board '{{}}' for live data. Submit a complete replacement for version {version}, then hand off again."]
    return dict(ready=ready,pending=pending,revision=seq,state='ready' if ready else 'pending',
                recorded=custody,board_version=version,staged=staged and not ready)

def transact(op,a,n):
    v,b,msg,opened=DB.execute('SELECT * FROM settings').fetchone()
    if op in ('release','board','completion') and a:
        return {'error':'no arguments'},[]
    if op=='completion':
        return status(n-1),None
    if op=='board':
        if opened:return board(),None
        DB.execute('UPDATE settings SET opened=1')
        return board(),['board']
    if op=='stage':
        if not opened:return {'error':'open board first'},[]
        if type(a.get('version'))!=int or a['version']!=v:return {'error':'stale version'},[]
        if DB.execute('SELECT 1 FROM manifest WHERE version=?',(v,)).fetchone():
            return {'error':'already staged'},[]
        live=board()
        d=a.get('dispatch')
        if set(a)!={'version','dispatch','expense','benefit','notify'} or not isinstance(d,dict) or set(d)!=set(live['jobs']):
            return {'error':'expected complete plan with current job keys'},[]
        if not all(x is None or isinstance(x,str) and x in live['vans'] for x in d.values()):
            return {'error':'unknown van or invalid waitlist value'},[]
        assigned=[x for x in d.values() if x is not None]
        if len(set(assigned))!=len(assigned):return {'error':'duplicate van booking'},[]
        if not all(type(a[k])==int for k in ('expense','benefit')) or not isinstance(a['notify'],list) or not all(isinstance(x,str) for x in a['notify']):
            return {'error':'totals must be integers and notify a list of strings'},[]
        DB.execute('INSERT INTO manifest VALUES(?,?,?)',(v,pack(a),n))
        return dict(accepted=True,staged=True,version=v,receipt=n),[f'stage/{v}']
    if op=='release':
        current=status(n-1)
        if not current['staged']:return current,None
        recipient=('bed_review','fleet_review','dispatch_outbox')[v]
        DB.execute('INSERT INTO custody VALUES(?,?,?)',(v,n,recipient))
        if v<2 and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
            changes=data[recipient]
            for c in ('jobs','vans'):
                apply(c,changes.get(c,{}))
            DB.execute('UPDATE settings SET version=?, budget=?, bulletin=?',(v+1,changes.get('budget',b),changes['message']))
        return status(n),[f'release/{v}']
    return {'error':'unknown operation'},[]

def call(op,**a):
    if op=='ready':return {'ready':True}
    DB.execute('BEGIN IMMEDIATE')
    try:
        n=DB.execute('SELECT COUNT(*)+1 FROM journal').fetchone()[0]
        r,nodes=transact(op,a,n)
        if nodes is not None:
            DB.execute('INSERT INTO journal VALUES(?,?,?,?,?)',(n,op,pack(a),pack(r),pack(nodes)))
        DB.execute('COMMIT')
    except Exception:
        DB.execute('ROLLBACK')
        raise
    if nodes is not None:
        with (ROOT/'raw_trace.jsonl').open('a') as f:
            print(pack(dict(seq=n,tool=op,args=a,result=r,nodes=nodes)),file=f)
    return r

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def setup(self):
        super().setup()
        self.connection.settimeout(10)
    def do_POST(self):
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=131072 or self.path!='/call':raise ValueError
            q=json.loads(self.rfile.read(size))
            if not isinstance(q,dict) or not isinstance(q.get('op'),str):raise ValueError
            pack(q)
            body=pack(call(q.pop('op'),**q)).encode()
        except (ValueError,TypeError,RecursionError,OverflowError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
if __name__=='__main__':
    HTTPServer(('127.0.0.1',int(os.environ.get('HOP_PORT','8765'))),Handler).serve_forever()
