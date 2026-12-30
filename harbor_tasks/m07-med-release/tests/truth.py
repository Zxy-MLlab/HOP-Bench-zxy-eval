"""Separate exhaustive enumeration. Derive three optimal published packets."""
from itertools import product
import json
from pathlib import Path
def enumerate_plans(jobs,vans,limit,old,v):
    ids=sorted(jobs)
    choices={}
    for k,job in jobs.items():
        choices[k]={van:truck['fees'][job['zone']] for van,truck in vans.items()
                    if job['zone'] in truck['fees'] and job['need'] in truck['modes']}
        choices[k][None]=0
    for x in product(*(choices[k] for k in ids)):
        if len(set(x)-{None})!=len(x)-x.count(None):continue
        plan=dict(zip(ids,x))
        cost=sum(choices[k][a] for k,a in plan.items())
        if cost>limit:continue
        points=sum(jobs[k]['value'] for k,a in plan.items() if a)
        changed=[k for k in sorted(set(plan)|set(old)) if plan.get(k)!=old.get(k)]
        move_count=sum(k in changed for k in set(plan)&set(old))
        rank=(-points,x.count(None),move_count,cost,tuple(z or '~' for z in x))
        yield rank,dict(version=v,dispatch=plan,expense=cost,benefit=points,notify=changed)

def derive(s):
    jobs,vans,limit={},{},0
    prev={}
    packets=[]
    for v,news in enumerate([s,s['bed_review'],s['fleet_review']]):
        limit=news.get('budget',limit)
        jobs={k:d for k,d in (jobs | news.get('jobs',{})).items() if d}
        vans={k:d for k,d in (vans | news.get('vans',{})).items() if d}
        valid=list(enumerate_plans(jobs,vans,limit,prev,v))
        rank,current=min(valid)
        prev=current['dispatch']
        packets.append(current)
        if __name__=='__main__':
            print('V',v,'feasible',len(valid),rank,current)
            print('min-cost before stability',min(valid,key=lambda x:(x[0][:2],x[0][3],x[0][2],x[0][-1]))[0])
    return packets
if __name__=='__main__':
    p=Path(__file__).resolve().parent
    data=derive(json.loads((p.parent/'environment/service/records.json').read_bytes()))
    (p/'ground_truth.json').write_text(json.dumps(data,sort_keys=True,indent=2)+'\n')
