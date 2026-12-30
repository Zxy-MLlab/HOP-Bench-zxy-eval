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

def resolve(role):
    current=role.copy()
    for change in opening['advisories']:
        if change['signed'] and change['match'] in [role['service_alias'],role['owner_team']]:
            current.update(change['updates'])
    if current['external_facing'] or current['tier']=='ELEVATED':current['mfa_required']=True
    return {k:current[k] for k in ('tier','scope','mfa_required')}
target={k:resolve(role) for k,role in opening['roles'].items()}
post({'target':target})
repairs=set()
for n in [1,2]:
    replicas=notice('wave'+str(n))['replicas']
    fixes={}
    for zone,rows in replicas.items():
        delta={k:v for k,v in target.items() if rows.get(k)!=v}
        if delta:
            fixes[zone]=delta
            repairs.update(delta)
    post({'patch/'+str(n):fixes})
last=notice('settled')
assert all(replica==target for replica in last['replicas'].values())
post({'verification':dict.fromkeys(opening['regions'],last['epoch'])})
file_report(dict(final_bundle=target,epoch=last['epoch'],repaired_roles=sorted(repairs)))
