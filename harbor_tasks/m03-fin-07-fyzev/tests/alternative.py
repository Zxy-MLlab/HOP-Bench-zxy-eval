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

from desk import project
apps=opening['applications']
post({'intake':dict((k,v['recipient']) for k,v in apps.items())})
q=notice('scope')
raw=project(q['grant'])['rows']
seen=set()
for k,who,why,rev,signed,flag,columns,style in sorted(q['contracts'],key=lambda x:-x[3]):
    a=apps[k]
    if k in seen or not signed or who!=a['recipient'] or why!=a['purpose']:continue
    seen.add(k)
    fields=[x for x in a['requested'] if x in columns]
    result={'REVOKED':'DENY REVOKED_RECIPIENT','FROZEN':'KEEP RECEIPT','WRONG_PURPOSE':'DENY PURPOSE','STATISTICS':'AGGREGATE ZONE_COUNTS'}.get(flag)
    if not result:
        result='SEND '+('LOCATION_TIME' if 'time' in fields else 'TICKET_AMOUNT' if 'amount' in fields else 'TICKET_ONLY')
    act,val=result.split()
    post({'review/'+k:{'recipient':who,'evidence_ids':['EV-'+k,a['source']],'value':val,'decision':act}})
    if fields:
        data={x:raw[k][x] for x in fields}
        if style=='suffix3':data['ticket']='***'+data['ticket'][-3:]
        a['delivery']={'recipient':who,'payload':data}
post({'outbox':{k:r['delivery'] for k,r in apps.items() if 'delivery' in r}})
book=state()['records']
file_report({'exports':book['outbox'],'records':{k:book['review/'+k]['decision'] for k in apps}})
