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
statement={name:[0,0,0,0,0] for name in opening['regions']}
peak={}
for n in [1,2]:
    replicas=notice('wave'+str(n))['replicas']
    fixes={}
    for zone,rows in replicas.items():
        delta={k:v for k,v in target.items() if rows.get(k)!=v}
        delta.update({role: None for role in rows.keys() - target.keys()})
        if delta:
            fixes[zone]=delta
    for zone in sorted(fixes):
        totals=statement[zone]
        for role,desired in fixes[zone].items():
            old=replicas[zone].get(role)
            if old is None:
                totals[0]+=1
                fee=4
            elif desired is None:
                totals[2]+=1
                fee=2
            else:
                totals[1]+=1
                fee=sum(old[key]!=desired[key] for key in desired)
            if role not in repairs:
                totals[4]+=2
                repairs.add(role)
            pair=(zone,role)
            if pair in peak:
                totals[3]+=1
            earlier=peak.get(pair,0)
            peak[pair]=max(earlier,fee)
            totals[4]+=peak[pair]-earlier
    post({'patch/'+str(n):fixes})
last=notice('settled')
assert all(replica==target for replica in last['replicas'].values())
assert set(last['applied_epoch']) == set(opening['regions'])
post({'verification':last['applied_epoch']})
file_report(dict(final_bundle=target,service_statement=statement,epoch=last['epoch'],repaired_roles=sorted(repairs)))
