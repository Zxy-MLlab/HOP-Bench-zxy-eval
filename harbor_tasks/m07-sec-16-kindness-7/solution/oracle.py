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

def allocate(jobs,limits,db):
    left=limits.copy()
    result={}
    order=lambda k:(jobs[k]['priority'],int(k.split('/')[1]))
    for key in sorted(jobs,key=order):
        desk=key.split('/')[0]
        a,b=db[key,'A'],db[key,'B']
        j=jobs[key]
        if 'SCOPE_DENIED' in (a['status'],b['status']):
            state,q='HOLD',None
        else:
            x,y=a['value'],b['value']
            n,u=j['need'],j['unit']
            candidate=max(0,min(n,x)-2*y)
            q=min(candidate,left[desk])//u*u
            left[desk]-=q
            state='FULL' if q==n else 'PART' if q else 'ZERO'
        result[key]=[a['id'],b['id'],state,q]
    return result



db={}
def schedule(rows):
    for r in rows:
        key=r['key'],r['source']
        if key not in db or (r['version'],r['attempt'])>(db[key]['version'],db[key]['attempt']): db[key]=r
    return allocate(opening['jobs'],opening['limits'],db)
initial=schedule(opening['rows'])
post({'draft':initial})
change=notice('r1')
final=schedule(change['rows'])
post({'publish':final})
packets=notice('receipts')
acks={}
for zone in opening['limits']:
    current=max((r for r in packets[zone] if r['run']==change['run'] and r['desk']==zone), key=lambda r:r['step'])
    expected={k:v for k,v in final.items() if k.startswith(zone+'/')}
    diff={k:v for k,v in expected.items() if current['lines'].get(k)!=v}
    if diff:
        post({'patch/'+zone:diff})
    fresh=state()['active'][zone]
    assert fresh['lines']==expected
    acks[zone]=dict(run=fresh['run'],step=fresh['step'])
    post({'ack/'+zone:acks[zone]})
delta={}
summary={d:[0,limit,0,0,0] for d,limit in opening['limits'].items()}
for k,row in final.items():
        old,new=initial[k][-1],row[-1]
        totals=summary[k.split('/')[0]]
        if new is None:
            totals[2]+=1
        else:
            totals[0]+=new
            totals[1]-=new
        delta[k]=None if old is None or new is None else new-old
        if delta[k]:
            totals[3 if delta[k]>0 else 4]+=abs(delta[k])

file_report(dict(acks=acks,delta=delta,summary=summary))
