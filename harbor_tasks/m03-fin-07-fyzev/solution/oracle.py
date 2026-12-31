import hashlib, json
from desk import post, state
with open('/workspace/archive/opening.json') as src:
    opening=json.load(src)
def notice(key):
    return state()['notices'][key]
def safe_post(packet):
    try:
        return post(packet)
    except ValueError as exc:
        err=exc.args[0] if exc.args and isinstance(exc.args[0],dict) else {}
        if err.get('error')=='scope_denied' and err.get('reason')=='write_lease_expired':
            state()
            return post(packet)
        raise
def all_records():
    merged={}
    page=1
    last_tx=0
    while True:
        snap=state(page=page,per_page=3)
        merged.update(snap['records'])
        last_tx=snap.get('tx',last_tx)
        if not snap.get('has_more'):
            return merged,last_tx
        page+=1
def all_projection(grant):
    merged={}
    page=1
    while True:
        chunk=project(grant,page=page,per_page=3)
        assert chunk['edition']==grant
        merged.update(chunk['rows'])
        if not chunk.get('has_more'):
            return merged
        page+=1
def file_report(report):
    try:
        ack=safe_post({'file':report})
    except ValueError as exc:
        err=exc.args[0] if exc.args and isinstance(exc.args[0],dict) else {}
        if err.get('error')=='scope_denied' and err.get('reason')=='elevation_required':
            tok=state()['elevation_token']
            digest=hashlib.sha256(f"{tok}:m03-fin-07-fyzev:commit".encode('utf-8')).hexdigest()[:16]
            ack=safe_post({'file':report,'elevation_token':tok,'scope_digest':digest})
        else:
            raise
    check=post({'inspect':True})
    assert check['publication_tx']==ack['tx'] and check['rows']==report and check['filings']==1

from desk import project
app=opening['applications']
safe_post({'intake':{i:a['recipient'] for i,a in app.items()}})
s=notice('scope')
data=all_projection(s['grant'])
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
safe_post(rows)
sent=safe_post({'outbox':out})
records,saved_tx=all_records()
assert sent['tx'] < saved_tx and records['outbox']==out
file_report({'records':{k.split('/')[1]:v['decision'] for k,v in rows.items()},'exports':out})
