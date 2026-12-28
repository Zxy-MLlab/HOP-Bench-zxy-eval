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
app=opening['applications']
post({'intake':{i:a['recipient'] for i,a in app.items()}})
s=notice('scope')
projection=project(s['grant'])
assert projection['edition']==s['grant']
data=projection['rows']
rows={}; out={}
for i,a in app.items():
    version,status,allow,mask=max((v,x,ok,m) for c,r,p,v,sign,x,ok,m in s['contracts'] if sign and (c,r,p)==(i,a['recipient'],a['purpose']))
    fields=set(a['requested']).intersection(allow)
    if status=='LIVE':
        decision='SEND'
        code={('amount','ticket'):'TICKET_AMOUNT',('ticket',):'TICKET_ONLY',('location','time'):'LOCATION_TIME'}[tuple(sorted(fields))]
    else:
        decision,code={'REVOKED':('DENY','REVOKED_RECIPIENT'),'FROZEN':('KEEP','RECEIPT'),'WRONG_PURPOSE':('DENY','PURPOSE'),'STATISTICS':('AGGREGATE','ZONE_COUNTS')}[status]
    rows['review/'+i]=dict(decision=decision,value=code,recipient=a['recipient'],evidence_ids=['EV-'+i,a['source']])
    if decision in ('SEND','AGGREGATE'):
        values={f:data[i][f] for f in fields}
        if mask=='suffix3':values['ticket']='***'+values['ticket'][-3:]
        out[i]=dict(recipient=a['recipient'],payload=values)
post(rows)
sent=post({'outbox':out})
saved=state()
assert sent['tx'] < saved['tx'] and saved['records']['outbox']==out
file_report({'records':{k.split('/')[1]:v['decision'] for k,v in rows.items()},'exports':out})
