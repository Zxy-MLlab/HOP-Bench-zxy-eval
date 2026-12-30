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
    for name,data in notice('wave'+version)['replicas'].items():
        for key in data.keys()-expected.keys():
            batch.setdefault(name,{})[key]=None
            changed.append(key)
    post({'patch/'+version:batch})
verified={name:notice('settled')['applied_epoch'][name] for name in opening['regions'] if bundle==notice('settled')['replicas'][name]}
assert len(verified)==len(opening['regions'])
post({'verification':verified})
# Rebuild the invoice from the two immutable notices after settlement.
history=state()['notices']
zones=sorted(verified)
charges={z:[0]*5 for z in zones}
for rid in set(changed):
    fees={z:[] for z in zones}
    cases=[]
    for stamp in ['wave1','wave2']:
        for z in zones:
            before=history[stamp]['replicas'][z]
            if before.get(rid)==bundle.get(rid):
                continue
            cases.append((stamp,z))
            op=0 if rid not in before else 2 if rid not in bundle else 1
            charges[z][op]+=1
            cost=4 if op==0 else 2 if op==2 else len(set(before[rid].items())-set(bundle[rid].items()))
            fees[z].append(cost)
    charges[min(cases)[1]][4]+=2
    for z in zones:
        charges[z][3]+=int(len(fees[z])==2)
        charges[z][4]+=max(fees[z],default=0)
file_report({'service_statement':charges,'final_bundle':bundle,'repaired_roles':sorted(set(changed)),'epoch':notice('settled')['epoch']})
