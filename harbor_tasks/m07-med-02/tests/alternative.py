import json
from desk import post, state
with open('/workspace/archive/opening.json') as src:
    opening=json.load(src)
def notice(key):
    return state()['notices'][key]
def file_report(report):
    ack=post({'file':report})
    check=post({'inspect':True})
    assert check['publication_tx']==ack['tx'] and check['rows']==report and check['filings']==1

claims=opening['claims']
post({'stage':claims})
patch=state()['notices']['revision']
for k in claims.keys()-set(opening['locked']):
    changes=[(v,x) for i,v,status,x in patch['entries'] if i==k and status=='signed']
    if changes:claims[k]=max(changes)[1]
post({'restage':claims})
pub={k:patch[k] for k in ('token','edition')}
pub['decisions']=state()['records']['restage']
post({'publish':pub})
a=state()['notices']['authority']
assert a['primary']==pub
repair={k:None for k in a['received'] if k not in claims}
repair.update({k:v for k,v in claims.items() if a['received'].get(k)!=v})
post({'certify':repair})
import sqlite3
db=sqlite3.connect(':memory:')
db.execute('create table payment(ref,rev,office,claim,status,cents)')
db.executemany('insert into payment values(?,?,?,?,?,?)',a['transfers'])
paid={(office,claim):cents for office,claim,cents in db.execute("""with ranked as (select *,row_number() over(partition by ref order by rev desc) rn from payment where status!='pending') select office,claim,sum(cents) from ranked where rn=1 and status='posted' group by office,claim""")}
queue={}
packet={}
for b in ('west','east'):
    owed={k:-v for (z,k),v in paid.items() if z==b}
    for k,term in opening['claim_terms'].items():
        if b==term['office'] and pub['decisions'][k]!='DENIED':
            owed[k]=owed.get(k,0)+term['approved' if pub['decisions'][k]=='APPROVED' else 'adjusted']
    packet['settle/'+b]={k:v for k,v in owed.items() if v!=0}
    queue[b]=sorted(k for k,v in owed.items() if v and max([(n,s) for z,i,n,s in a['callbacks'] if z==b and i==k],default=(0,None))[1]!='accepted')
post(packet)
post({'exceptions':queue})
file_report({'task_id':opening['task'],'published_batch_version':pub['edition'],'final_decisions':pub['decisions'],'locked_denial_preserved':next(iter(opening['locked'])),'stale_v1_rejected':patch['invalidated']==opening['edition'],'ledger_readback_verified':a['primary']==pub})
