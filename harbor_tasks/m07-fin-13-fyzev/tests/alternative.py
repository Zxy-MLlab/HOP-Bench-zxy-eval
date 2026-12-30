import json,subprocess
from collections import defaultdict
from fractions import Fraction
def row(r):
    ideal={k:r['pool']*Fraction(q,sum(r['shares'].values())) for k,q in r['shares'].items()}
    pay={k:int(q) for k,q in ideal.items()}
    due=[]
    while sum(pay.values())<r['pool']:
        k=max(r['priority'],key=lambda h:ideal[h]-pay[h])
        pay[k]+=1
        due.append(k)
    return [pay,due,{k:pay[k]-v for k,v in r['posted'].items()}]


def desk(packet=None):
    return json.loads(subprocess.check_output(['desk','state'] if packet is None else ['desk','post',json.dumps(packet)]))

def valid(batch,t):
    return [v for v in batch if v['effective']<=t and v['cycle']=='current' and v['signed']]

first=json.load(open('archive/opening.json'))
keys=first['ids']
ledger=[]
saved={}
for rev in [0,1,2]:
    read=desk()['notices']['r%d'%rev] if rev else first
    for feed in read['streams']:
        for p in valid(read['streams'][feed],rev):
            ledger.append((int(p['rev']),-rev,feed,p))
    rows=defaultdict(dict)
    for _,_,_,p in sorted(sorted(ledger,key=lambda t:t[2],reverse=True),key=lambda t:t[:2]):
        rows[p['key']].update(p['patch'])
    if 'correction' in read:
        adjust=read['correction']
        event=sorted(valid(adjust['events'],rev),key=lambda t:int(t['serial']))[-1]
        rows[adjust['key']].update(event['patch'])
    saved[rev]={k:row(rows[k]) for k in keys}
    record=saved[rev]
    if 'grants' in read:
        record={'records':record,'grants':read['grants']}
    desk({'seal/%d'%rev:record})
notice=desk()['notices']['audit']
report={'sealed':saved[2]}
if 'replica_versions' in notice:
    got={k:saved[n][k] for k,n in notice['replica_versions'].items()}
    resend={k:v for k,v in saved[2].items() if got.get(k)!=v}
    desk({'repair':resend})
    report['repaired']=sorted(resend)
audit={}
for key in notice['targets']:
    fields=rows[key].copy()
    latest={}
    for rec in valid(notice['observations'],notice['as_of']):
        if rec['key']==key:
            for f,v in rec['patch'].items():
                if f not in latest or latest[f]<int(rec['serial']):
                    latest[f]=int(rec['serial'])
                    fields[f]=v
    audit[key]=row(fields)
report['review']={'records':audit,'changed':sorted(set(k for k,v in audit.items() if v!=saved[2][k]))}
desk({'review':report['review']})
desk({'file':report})
assert desk({'inspect':True})['filings']==1
