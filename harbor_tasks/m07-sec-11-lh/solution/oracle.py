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

o=opening
post({'stage':{k:o[k] for k in ('bundle','version','manifest','attempt')}|dict(items=sorted(x['item_id'] for x in o['items']))})
rev=notice('revision')
passed=[x for x in rev['callbacks'] if x['status']=='PASSED']
v=rev['version']
good,={x['attempt'] for x in passed if x['version']==v and x['manifest']==rev['manifest']}
ignored=sorted({x['attempt'] for x in passed if x['version']<v})
post({'validation':dict(version=v,manifest=rev['manifest'],attempt=good,ignored_attempts=ignored)})
hold=[]; review=[]; publish=[]
for x in sorted(o['items'],key=lambda a:a['item_id']):
    a=(o['assets']|rev['asset_changes'])[x['ref1']]
    b=o['legal'][x['ref2']]
    if a.get('embargo_active') or a.get('pii_unredacted') or b.get('legal_hold'):dst=hold
    elif 'SCOPE_DENIED' in [a['status'],b['status']] or not x['evidence_complete'] or not b.get('clearance_signed',True):dst=review
    else:dst=publish
    dst.append(x['item_id'])
post({'exceptions':dict(hold_only=hold,review=review)})
packet=dict(version=v,attempt=good,items=publish)
post({'publish':packet})
audit=notice('authority')
assert audit['publication_count']==1 and audit['primary']==packet
cached=set(audit['cache']['items'])
post({'reconcile':dict(remove=sorted(cached-set(publish)),restore=sorted(set(publish)-cached))})
dist=notice('distribution')
assert dist['items']==publish and dist['publication']==packet
post({'certify':dict(active_version=v,accepted_attempt=good,published_items=publish,publication_count=audit['publication_count'],receipt=dist['receipt'],authority_verified=True)})
file_report(dict(task_id=o['task_id'],version=v,attempt=good,ignored_attempts=ignored,published=publish,hold_only=hold,review=review,receipt=dist['receipt']))
