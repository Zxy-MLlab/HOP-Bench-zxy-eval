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

table=opening['roles']
lookup={row[x]:k for k,row in table.items() for x in ('owner_team','service_alias')}
for item in opening['advisories']:
    if item['signed']:table[lookup[item['match']]].update(item['updates'])
bundle={}
for k,r in table.items():
    bundle[k]=dict(tier=r['tier'],scope=r['scope'],mfa_required=any([r['external_facing'],r['mfa_required'],r['tier']=='ELEVATED']))
post({'target':bundle})
changed=[]
for version in ('1','2'):
    expected=state()['records']['target']
    batch={}
    for key,rule in expected.items():
        for name,data in notice('wave'+version)['replicas'].items():
            if key not in data or data[key]!=rule:
                batch.setdefault(name,{})[key]=rule
                changed.append(key)
    post({'patch/'+version:batch})
verified={name:notice('settled')['epoch'] for name in opening['regions'] if bundle==notice('settled')['replicas'][name]}
assert len(verified)==len(opening['regions'])
post({'verification':verified})
file_report({'final_bundle':bundle,'repaired_roles':sorted(set(changed)),'epoch':max(verified.values())})
