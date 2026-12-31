"""Ground truth via relational ranking, separate from the reference and deployed service."""
import sys,sqlite3,hashlib,json
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'environment/service'))
from feed import HEADER,feed,MERCHANTS,mandates

def derive():
    rows=list(feed())
    lines=[','.join(map(str,row)) for row in rows]
    report='\n'.join([HEADER]+lines)+'\n'
    digest=hashlib.sha256(report.encode()).hexdigest()
    check=dict(bytes=len(report.encode()),rows=len(rows),sha256=digest,markers={str(i):rows[i-1][-1] for i in (1,315,630)})
    s=sqlite3.connect(':memory:')
    s.executescript('CREATE TABLE feed(seq,t,scheme,terminal,ref,m,v,status,kind,amount,fee,advice);CREATE TABLE reserves(m,v,amt,status);CREATE TABLE accounts(m);')
    s.executemany('insert into feed values(?,?,?,?,?,?,?,?,?,?,?,?)',rows)
    s.executemany('insert into reserves values(?,?,?,?)',mandates())
    s.executemany('insert into accounts values(?)',[(m,) for m in MERCHANTS])
    sql="""
    WITH ranked AS (
      SELECT *,rank() OVER (PARTITION BY scheme,ref ORDER BY v DESC) AS r
      FROM feed WHERE status IN ('VOID','POSTED')
    ), amounts AS (
      SELECT m,sum(CASE WHEN kind='REFUND' THEN -amount ELSE amount END-fee) AS net
      FROM ranked WHERE r=1 AND status='POSTED' GROUP BY m
    ), frozen AS (
      SELECT m,amt FROM reserves WHERE status='SIGNED' AND (m,v) IN
        (SELECT m,max(v) FROM reserves WHERE status='SIGNED' GROUP BY m)
    ), funds AS (
      SELECT m,coalesce(net,0) n,min(max(coalesce(net,0),0),coalesce(amt,0)) f
      FROM accounts LEFT JOIN amounts USING(m) LEFT JOIN frozen USING(m)
    )
    SELECT m,n,max(n-f,0),f FROM funds
    """
    result={m:[n,p,f] for m,n,p,f in s.execute(sql)}
    return dict(cycle='ACQUIRING-20260618',sha256=digest,payouts=result),check

if __name__=='__main__':
    for name,value in zip(('ground_truth','statement_check'),derive()):
        p=root/'tests'/(name+'.json')
        if '--regenerate' in sys.argv:p.write_text(json.dumps(value,indent=2)+'\n')
        assert json.loads(p.read_text())==value
        print(name,value)
