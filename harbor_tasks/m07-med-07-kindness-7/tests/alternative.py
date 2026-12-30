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

import math
def boxes(data):
    return {i:math.ceil(max(0,x['items']-x['withdrawn'])/x['bundle']) for i,x in data.items()}
d={}
for u in sorted(opening['units'],reverse=True):
    d[u]=boxes(opening['units'][u])
    post({'draft/'+u:d[u]})
rev=notice('revision')
p={u:rows|boxes(rev['replace'][u]) for u,rows in d.items()}
post({'publication':{'version':rev['version'],'units':p}})
delivery=state()['records']['publication']
assert delivery['version']==2 and delivery['units']==p
z=notice('authority')
totals={k:sum(r.values()) for k,r in p.items()}
by_unit={}
assert z['edition']==delivery['version']
for row in sorted(z['proofs'],key=lambda x:x['seq']):
    if row['signed'] and row['version']==delivery['version']:by_unit[row['unit']]=row
for k in sorted(p,reverse=True):
    check=by_unit[k]
    authorized=(check['status'],check['control'],check['count'])==('ACCEPTED',totals[k],len(p[k]))
    combined={}
    for page in z['custody'][k]:combined.update(page)
    ledger={i:combined[i]-n for i,n in p[k].items()}
    post({'cases/'+k:{i:n for i,n in ledger.items() if n}})
    post({'attest/'+k:dict(physical=totals[k]+sum(ledger.values()),reference=check['ref'],disposition=('HOLD','ACCEPT')[authorized])})
file_report(dict(drafts=d,published=p,totals=totals,changed={k:sorted(i for i,v in d[k].items() if p[k][i]!=v) for k in d}))
