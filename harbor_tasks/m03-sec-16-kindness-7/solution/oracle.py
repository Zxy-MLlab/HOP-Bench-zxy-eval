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

from desk import evidence
def assess(terms,level,data):
    if level=='BLOCKED':
        return ['?','?']
    if level=='SUMMARY':
        return data
    if level=='EMPTY':
        return ['N','?']
    latest={}
    for step,rev,start,end,count in data:
        if step not in latest or rev>latest[step][0]:
            latest[step]=(rev,start,end,count)
    current='HUB'
    valid=True
    witnesses=[]
    for expected,step in enumerate(sorted(latest),1):
        _,start,end,count=latest[step]
        valid=valid and expected==step and start==current
        current=end
        witnesses.append(count)
    signed=min(witnesses)>=2
    return ['Y' if valid and current==terms else 'N','Y' if signed else 'N']


def decide(rows):
    flags=set(x for pair in rows for x in pair)
    if 'N' in flags:
        return 'HOLD'
    return 'CHECK' if '?' in flags else 'ACCEPT'



def gather(doc):
    result,proof={},{}
    for key,mode in doc['scope'].items():
        item=evidence(mode,[key])['items'][key]
        if item['status']=='SCOPE_DENIED':
            item=evidence('brief',[key])['items'][key]
        proof[key]=item['status']
        result[key]=assess(doc['terms'][key],proof[key],item['value'])
    return result,proof
local,proof=gather(opening)
first={h:decide(local[k] for k in v) for h,v in opening['groups'].items()}
post({'intake':dict(local=local,action=first,proof=proof)})
current=notice('r1')
changed,new=gather(current)
post({'renewals':dict(local=changed,proof=new)})
local.update(changed)
alerts={}
for k,level in new.items():
    if proof[k] in ('DETAIL','EMPTY') and level in ('BLOCKED','SUMMARY'):
        affected=sorted({g for doc in (opening,current) for g,keys in doc['groups'].items() if k in keys})
        post({'notice/'+k:dict(old=proof[k],new=level,groups=affected)})
        alerts[k]=affected
proof.update(new)
final={}
for group,keys in current['groups'].items():
    final[group]=decide(local[k] for k in keys)
    if set(keys)!=set(opening['groups'][group]) or set(keys)&new.keys():
        post({'review/'+group:dict(action=final[group],change='REPLACE' if final[group]!=first[group] else 'REAFFIRM',notices=sorted(k for k in alerts if group in alerts[k]))})
file_report(dict(local=local,action=final,proof=proof))
