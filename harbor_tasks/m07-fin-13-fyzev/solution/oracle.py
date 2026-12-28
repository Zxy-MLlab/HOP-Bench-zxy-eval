import json, copy
from desk import state, post
def row(p):
    n=sum(p['shares'].values())
    parts={k:divmod(q*p['pool'],n) for k,q in p['shares'].items()}
    cents={k:v for k,(v,_) in parts.items()}
    order=sorted(p['priority'],key=lambda k:-parts[k][1])[:p['pool']-sum(cents.values())]
    for k in order:cents[k]+=1
    return [cents,order,{k:v-p['posted'][k] for k,v in cents.items()}]


def eligible(x,cut):
    return x['signed'] and x['cycle']=='current' and x['effective']<=cut

data=json.load(open('archive/opening.json'))
medical='grants' in data
records={k:{} for k in data['ids']}
winners={}
history=[]
for i in range(3):
    wave=data if i==0 else state()['notices']['r'+str(i)]
    for source,changes in wave['streams'].items():
        for x in changes:
            if not eligible(x,i):
                continue
            rank=(-int(x['rev']),i,source)
            for field,value in x['patch'].items():
                pair=x['key'],field
                if pair not in winners or rank<winners[pair]:
                    records[x['key']][field]=value
                    winners[pair]=rank
    if i==2:
        c=wave['correction']
        change=max((x for x in c['events'] if eligible(x,2)),key=lambda x:int(x['serial']))
        records[c['key']].update(change['patch'])
    rows={k:row(p) for k,p in records.items()}
    history.append(rows)
    post({'seal/'+str(i):dict(grants=wave['grants'],records=rows) if medical else rows})

review=state()['notices']['audit']
work={k:copy.deepcopy(records[k]) for k in review['targets']}
for x in sorted(review['observations'],key=lambda q:int(q['serial'])):
    if x['key'] in work and eligible(x,review['as_of']):
        work[x['key']].update(x['patch'])
checked={k:row(p) for k,p in work.items()}
r=dict(records=checked,changed=sorted(k for k in checked if checked[k]!=rows[k]))
post({'review':r})
report=dict(sealed=rows,review=r)
if not medical:
    receiver=review['replica_versions']
    repair={k:v for k,v in rows.items() if k not in receiver or history[receiver[k]][k]!=v}
    post({'repair':repair})
    report['repaired']=sorted(repair)
receipt = post({'file': report})
check = post({'inspect': True})
assert check['filings'] == 1 and check['rows'] == report and check['publication_tx'] == receipt['tx']
