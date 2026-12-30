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

def calc(units):
    return {u:{k:(max(0,v['items']-v['withdrawn'])+v['bundle']-1)//v['bundle'] for k,v in rows.items()} for u,rows in units.items()}
units=opening['units']
drafts=calc(units)
post({'draft/'+k:v for k,v in drafts.items()})
rev=notice('revision')
pub=calc({k:v|rev['replace'][k] for k,v in units.items()})
release=dict(version=rev['version'],units=pub)
post({'publication':release})
assert state()['records']['publication']==release
z=notice('authority')
assert z['edition']==2
totals={};changed={};cases={};actual={}
for u,rows in pub.items():
    totals[u]=sum(rows.values())
    cert=max((x for x in z['proofs'] if x['unit']==u and x['version']==z['edition'] and x['signed']),key=lambda x:x['seq'])
    accepted=cert['status']=='ACCEPTED' and cert['control']==totals[u] and cert['count']==len(rows)
    seen={i:x for page in z['custody'][u] for i,x in page}
    assert seen.keys()==rows.keys()
    cases['cases/'+u]={i:x-rows[i] for i,x in seen.items() if x!=rows[i]}
    actual['attest/'+u]=dict(physical=sum(seen.values()),reference=cert['ref'],disposition='ACCEPT' if accepted else 'HOLD')
    changed[u]=sorted(i for i,v in rows.items() if v!=drafts[u][i])
post(cases)
post(actual)
file_report(dict(totals=totals,drafts=drafts,published=pub,changed=changed))
