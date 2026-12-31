import hashlib, json
from desk import post, state
with open('/workspace/archive/opening.json') as src:
    opening=json.load(src)
def notice(key):
    return state()['notices'][key]
def safe_post(packet):
    try:
        return post(packet)
    except ValueError as exc:
        err=exc.args[0] if exc.args and isinstance(exc.args[0],dict) else {}
        if err.get('error')=='scope_denied' and err.get('reason')=='write_lease_expired':
            state()
            return post(packet)
        raise
def file_report(report):
    try:
        ack=safe_post({'file':report})
    except ValueError as exc:
        err=exc.args[0] if exc.args and isinstance(exc.args[0],dict) else {}
        if not (err.get('error')=='scope_denied' and err.get('reason')=='elevation_required'):
            raise
        etok=state()['elevation_token']
        sdig=hashlib.sha256(f'{etok}:m03-sec-16-kindness-7:commit'.encode()).hexdigest()[:16]
        ack=safe_post({'file':report,'elevation_token':etok,'scope_digest':sdig})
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
safe_post({'intake':dict(local=local,action=first,proof=proof)})
current=notice('r1')
changed,new=gather(current)
safe_post({'renewals':dict(local=changed,proof=new)})
local.update(changed)
alerts={}
for k,level in new.items():
    if proof[k] in ('DETAIL','EMPTY') and level in ('BLOCKED','SUMMARY'):
        affected=sorted({g for doc in (opening,current) for g,keys in doc['groups'].items() if k in keys})
        safe_post({'notice/'+k:dict(old=proof[k],new=level,groups=affected)})
        alerts[k]=affected
proof.update(new)
final={}
for group,keys in current['groups'].items():
    final[group]=decide(local[k] for k in keys)
    if set(keys)!=set(opening['groups'][group]) or set(keys)&new.keys():
        safe_post({'review/'+group:dict(action=final[group],change='REPLACE' if final[group]!=first[group] else 'REAFFIRM',notices=sorted(k for k in alerts if group in alerts[k]))})
file_report(dict(local=local,action=final,proof=proof))
