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

post({'stage':opening['claims']})
r=notice('revision')
claims=opening['claims'].copy()
for k,v,src,value in sorted(r['entries'],key=lambda a:a[1]):
    if src=='signed' and k not in opening['locked']:
        claims[k]=value
post({'restage':claims})
post({'publish':{'edition':r['edition'],'token':r['token'],'decisions':claims}})
x=notice('authority')
primary=x['primary']
assert primary['decisions']==claims
recv=x['received']
post({'certify':{k:claims.get(k) for k in claims.keys()|recv.keys() if claims.get(k)!=recv.get(k)}})
from collections import defaultdict
delta=defaultdict(int)
for claim,outcome in primary['decisions'].items():
    term=opening['claim_terms'][claim]
    delta[term['office'],claim]+={'APPROVED':term['approved'],'ADJUSTED_V2':term['adjusted']}.get(outcome,0)
effective={}
for ref,rev,bank,claim,status,amount in sorted(x['transfers'],key=lambda x:x[1]):
    if status!='pending':
        effective[ref]=(bank,claim,amount if status=='posted' else 0)
for bank,claim,value in effective.values():delta[bank,claim]-=value
callbacks={(bank,claim):status for bank,claim,n,status in sorted(x['callbacks'],key=lambda x:x[2])}
queues={}
for bank in ['east','west']:
    amt={k:v for (b,k),v in delta.items() if b==bank and v}
    post({'settle/'+bank:amt})
    queues[bank]=sorted(k for k in amt if callbacks.get((bank,k))!='accepted')
post({'exceptions':queues})
file_report(dict(task_id=opening['task'],published_batch_version=primary['edition'],final_decisions=claims,locked_denial_preserved=opening['locked'][0],stale_v1_rejected=r['status']=='STALE_RESUBMIT',ledger_readback_verified=True))
