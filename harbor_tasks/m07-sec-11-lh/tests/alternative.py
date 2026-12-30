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

o=opening; items={x['item_id']:x for x in o['items']}
post({'stage':dict(items=sorted(items),attempt=o['attempt'],bundle=o['bundle'],version=o['version'],manifest=o['manifest'])})
r=notice('revision')
o['assets'].update(r['asset_changes'])
flags={k:o['assets'][x['ref1']]|o['legal'][x['ref2']] for k,x in items.items()}
denied={k for k,x in items.items() if any(v['status']=='SCOPE_DENIED' for v in (o['assets'][x['ref1']],o['legal'][x['ref2']]))}
h={k for k,a in flags.items() if any(a.get(label) for label in ('embargo_active','pii_unredacted','legal_hold'))}
e=(denied|{k for k,x in items.items() if not x['evidence_complete'] or flags[k].get('clearance_signed') is False})-h
out=dict(hold_only=sorted(h),review=sorted(e))
post({'exceptions':out})
valid={(a['version'],a['manifest']):a['attempt'] for a in r['callbacks'] if a['status']=='PASSED'}
v=r['version']; a=valid[v,r['manifest']]
old=sorted({k for (i,m),k in valid.items() if i<v})
post({'validation':dict(version=v,manifest=r['manifest'],attempt=a,ignored_attempts=old)})
post({'publish':dict(version=v,attempt=a,items=sorted(items.keys()-h-e))})
s=notice('authority');b=s['primary']
assert b==state()['records']['publish'] and b['version']==v and s['publication_count']==1
prior=s['cache']['items']
post({'reconcile':{'remove':[k for k in prior if k not in b['items']],'restore':[k for k in b['items'] if k not in prior]}})
settled=notice('distribution')
assert settled['items']==b['items'] and settled['publication']==b
post({'certify':dict(active_version=b['version'],accepted_attempt=b['attempt'],published_items=b['items'],publication_count=1,receipt=settled['receipt'],authority_verified=True)})
file_report(out|dict(task_id=o['task_id'],attempt=a,ignored_attempts=old,version=v,receipt=settled['receipt'],published=b['items']))
