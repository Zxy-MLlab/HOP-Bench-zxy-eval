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

def schedule(source):
    idx={(r['key'],r['source']):r for r in sorted(source,key=lambda r:(r['version'],r['attempt']))}
    answer={}
    for zone,available in opening['limits'].items():
        keys=[k for k in opening['jobs'] if k.startswith(zone+'/')]
        for key in sorted(keys,key=lambda k:(opening['jobs'][k]['priority'],int(k[2:]))):
            job=opening['jobs'][key]
            a,b=idx[key,'A'],idx[key,'B']
            if a['status']!='OK' or b['status']!='OK': q,label=None,'HOLD'
            else:
                capacity=max(0,min(job["need"],a["value"])-2*b["value"])
                q=max(range(0,min(capacity,available)+1,job['unit']))
                label='ZERO' if not q else ('FULL' if q==job['need'] else 'PART')
                available-=q
            answer[key]=[a['id'],b['id'],label,q]
    return answer
base=schedule(opening['rows'])
post({'draft':base})
change=notice('r1')
current=schedule(opening['rows']+change['rows'])
post({'publish':current})
fix={}
for zone,batch in notice('receipts').items():
    rows=[v for v in batch if (v['desk'],v['run'])==(zone,change['run'])]
    seen=sorted(rows,key=lambda item:item['step'])[-1]['lines']
    for k,v in current.items():
        if k.startswith(zone+'/') and seen.get(k)!=v:fix.setdefault('patch/'+zone,{})[k]=v
if fix:post(fix)
received=state()['active']
assert {k:v for r in received.values() for k,v in r['lines'].items()}==current
acks={zone:{'run':r['run'],'step':r['step']} for zone,r in received.items()}
post({'ack/'+z:v for z,v in acks.items()})
delta={k:(None if None in (old[-1],current[k][-1]) else current[k][-1]-old[-1]) for k,old in base.items()}
summary={}
for zone,total in opening['limits'].items():
    keys=[k for k in current if k.startswith(zone+'/')]
    nums=[current[k][-1] for k in keys]
    paid=sum(x or 0 for x in nums)
    variations=[delta[k] or 0 for k in keys]
    summary[zone]=[paid,total-paid,nums.count(None),sum(max(0,x) for x in variations),sum(max(0,-x) for x in variations)]
file_report(dict(acks=acks,delta=delta,summary=summary))
