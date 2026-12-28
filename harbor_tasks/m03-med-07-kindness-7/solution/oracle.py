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

files={}
for unit,rows in opening['units'].items():
    files.update(rows)
    post({'scope/'+unit:sorted(i for i,r in rows.items() if r['kind']=='partial')})
one=notice('r1')
for i,parts in one['released'].items():
    files[i]=dict(kind='full',parts=parts)
for i,tail in one['tails'].items():
    prefix=one['reissues'].get(i,files[i]['prefix'])
    if tail[0]!=prefix[-1]:
        post({'rescan/'+i:tail[0]})
    else:
        files[i]['parts']=prefix+tail[1:]
for i,record in notice('r2')['rescanned'].items():
    assert record['prefix'][-1]==record['tail'][0]
    files[i]['parts']=record['prefix']+record['tail'][1:]
value,residual,src={},{},{}
for i,r in files.items():
    src[i]=r['kind']
    value[i]=residual[i]=None
    if 'parts' in r:
        p,d,s,w=r['parts']
        ends=[0]+one['dividers'].get(i,[])+[max(0,p-d-w)]
        data=[divmod(b-a,s) for a,b in zip(ends,ends[1:])]
        value[i],residual[i]=map(sum,zip(*data))
for unit,rows in opening['units'].items():
    post({'loose/'+unit:{k:residual[k] for k in rows if residual[k]}})
bulletin=notice('cases')
links={k:(1,v) for k,v in opening['followup'].items()}
for page in bulletin['changes']:
    for e in page:
        if e['status']=='signed' and e['revision']>links[e['key']][0]:
            links[e['key']]=e['revision'],e['value']
disclosure={}
for c,(_,keys) in links.items():
    kinds={src[k] for k in keys}
    result='restricted' if 'denied' in kinds else 'incomplete' if 'empty' in kinds else sum(value[k] for k in keys)
    disclosure[c]=result
    if isinstance(result,str):post({'gap/'+c:result})
report=dict(value=value,residual=residual,source=src,disclosure=disclosure)
sample=bulletin['review']
report['controls']={r['sample']:report[sample['field']][r['key']] for r in sample['schedule']}
file_report(report)
