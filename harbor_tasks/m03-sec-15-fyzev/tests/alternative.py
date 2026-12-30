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
def assess(doc):
    out={}
    for channel,reason in [('brief','REDACTED_BRIEF'),('full','FULL_READ')]:
        keys=sorted((k for k,v in doc['scope'].items() if v==channel),reverse=True)
        if not keys:continue
        for k,src in evidence(channel,keys)['items'].items():
            if src['status']=='SCOPE_DENIED':
                src=evidence('brief',[k])['items'][k]
            reason_for_key='REDACTED_BRIEF' if src['status']=='SUMMARY' else reason
            for row in sorted(src['observations'],key=lambda x:x['rev']):
                if row['signed']:
                    n=row['level']
                    out[k]={'classification':'QUARANTINE' if n>2 else 'REMEDIATE' if n else 'COMPLIANT','risk_code':row['code'],'access_mode':reason_for_key}
    return out
post({'intake':assess(opening)})
add=assess(state()['notices']['r1'])
post({'audit/'+i:v for i,v in add.items()})
both={**state()['records']['intake'],**add}
ref={i:r['risk_code'] for i,r in both.items() if r['classification'].startswith('Q')}
post({'referrals':ref})
release=state()['notices']['r2']
register={}
for channel in ['full','brief']:
    todo=[k for k in ref if release['scope'][k]==channel]
    if not todo:continue
    for key,row in evidence(channel,todo)['items'].items():
        if 'alias' not in row:
            row=evidence('brief',[key])['items'][key]
        register[row['alias']]='WITHHELD' if row['status']=='SUMMARY' else ref[key]
post({'disclosure':register})
file_report({'referrals':ref,'findings':both,'disclosure':register})
