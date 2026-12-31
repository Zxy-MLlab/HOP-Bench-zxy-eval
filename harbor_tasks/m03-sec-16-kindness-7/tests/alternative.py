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
def flag(ok): return 'Y' if ok else 'N'
def local(term,item):
    data=item['value']
    if item['status']=='EMPTY':return ['N','?']
    if item['status']=='BLOCKED':return ['?','?']
    if item['status']=='SUMMARY':return data
    last={x[0]:x for x in sorted(data,key=lambda r:r[1])}
    route='HUB'
    good=True
    for ix in range(1,len(last)+1):
        if ix not in last or route!=last[ix][2]:
            good=False
            break
        route=last[ix][3]
    return [flag(good and route==term),flag(all(r[-1]>1 for r in last.values()))]
def load_sheet(doc):
    pool={}
    for mode in ['full','brief']:
        todo=[k for k in doc['terms'] if doc['scope'][k]==mode or (k in pool and pool[k]['status']=='SCOPE_DENIED')]
        if todo: pool.update(evidence(mode,todo)['items'])
    return dict(local={k:local(doc['terms'][k],v) for k,v in pool.items()},proof={k:v['status'] for k,v in pool.items()})
def decide(groups,book):
    priorities={'Y':0,'?':1,'N':2}
    return {h:['ACCEPT','CHECK','HOLD'][max(priorities[s] for k in members for s in book['local'][k])] for h,members in groups.items()}
old=load_sheet(opening)
old['action']=decide(opening['groups'],old)
post({'intake':old})
doc=state()['notices']['r1']
fresh=load_sheet(doc)
post({'renewals':fresh})
merged={k:{**old[k],**fresh[k]} for k in fresh}
merged['action']=decide(doc['groups'],merged)
messages={}
for k,now in fresh['proof'].items():
    prior=old['proof'][k]
    if prior in ['DETAIL','EMPTY'] and now in ['SUMMARY','BLOCKED']:
        groups=[g for g,ids in doc['groups'].items() if k in ids+opening['groups'][g]]
        messages['notice/'+k]={'old':prior,'new':now,'groups':sorted(groups,reverse=True)}
if messages:post(messages)
result={}
for g,members in reversed(list(doc['groups'].items())):
    if set(members)==set(opening['groups'][g]) and not set(fresh['local']).intersection(members): continue
    latest=merged['action'][g]
    result['review/'+g]={'action':latest,'change':'REAFFIRM' if old['action'][g]==latest else 'REPLACE','notices':sorted((k[7:] for k,v in messages.items() if g in v['groups']),reverse=True)}
post(result)
file_report(merged)
