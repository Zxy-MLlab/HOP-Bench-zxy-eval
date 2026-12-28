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
def evaluate(scope):
    data={}
    for key,mode in scope.items():
        item=evidence(mode,[key])['items'][key]
        if item['status']=='SCOPE_DENIED':
            item=evidence('brief',[key])['items'][key]
        row=max((x for x in item['observations'] if x['signed']),key=lambda x:x['rev'])
        category=['COMPLIANT','REMEDIATE','REMEDIATE','QUARANTINE','QUARANTINE'][row['level']]
        data[key]=dict(classification=category,access_mode={'DETAIL':'FULL_READ','SUMMARY':'REDACTED_BRIEF'}[item['status']],risk_code=row['code'])
    return data
all_rows=evaluate(opening['scope'])
post({'intake':all_rows})
late=evaluate(notice('r1')['scope'])
for k,v in late.items():
    post({'audit/'+k:v})
all_rows.update(late)
target={k:v['risk_code'] for k,v in all_rows.items() if v['classification']=='QUARANTINE'}
post({'referrals':target})
export={}
permission=notice('r2')['scope']
for key,code in target.items():
    row=evidence(permission[key],[key])['items'][key]
    if row['status']=='SCOPE_DENIED':
        row=evidence('brief',[key])['items'][key]
    export[row['alias']]=code if row['status']=='DETAIL' else 'WITHHELD'
post({'disclosure':export})
file_report(dict(findings=all_rows,referrals=target,disclosure=export))
