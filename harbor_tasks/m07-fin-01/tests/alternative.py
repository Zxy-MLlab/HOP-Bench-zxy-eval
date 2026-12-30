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

from collections import defaultdict
orders={};pending=[];invalid=[];pay={}
for k,row in opening['mapping'].items():
    orders[k]=opening['orders'][row['order']]
    if opening['invoices'][row['invoice']]!=orders[k]:invalid.append(k)
    if opening['refunds'][row['refund']]=='TIMEOUT':pending.append(row['refund'])
    pay[row['payment']]=k
post(dict(request={'pending_refunds':sorted(pending),'invoice_exceptions':sorted(invalid),'payment_count':len(pay)}))
carrier=state()['notices']['clearing']; groups=defaultdict(list)
for row in carrier['payments']:groups[row['entity_id']].append(row)
stale=[]; ver={}; effective={}
pair=lambda x:[x['version'],x['attempt']]
for pid,base in opening['payments'].items():
    history=[base]+groups.get(pid,[])
    for j in range(1,len(history)):
        v,w=pair(max(history[:j],key=pair));x,y=pair(history[j])
        if [x,y]<[v,w]:stale.append({'txn_id':pay[pid],'entity_id':pid,'discarded_version':x,'discarded_attempt':y,'kept_version':v,'kept_attempt':w})
    best=max(history,key=pair)
    effective[pay[pid]]=best
    if len(history)>1: ver[pid]=pair(best)
post({'versions':ver})
post({'pending':carrier['refunds']})
f=opening['refunds']|carrier['refunds']
labels={k:'MATCHED' for k in orders}
for k,p in effective.items():
    if p['paid']!=orders[k]: labels[k]='AMOUNT_MISMATCH'
    r=f[opening['mapping'][k]['refund']]
    if r=='completed' or p['status']=='refunded':labels[k]='REFUNDED_CLOSED'
    if r=='SCOPE_DENIED':labels[k]='UNVERIFIED_DENIED'
post(dict(decisions=labels))
by={s:sorted(k for k in labels if labels[k]==s) for s in set(labels.values())}
file_report({'summary_counts':{k:len(v) for k,v in by.items()},'mismatched_txns':by['AMOUNT_MISMATCH'],'denied_unverified_txns':by['UNVERIFIED_DENIED'],'refunded_v2_txns':sorted(k for k in orders if effective[k]['version']==2 and effective[k]['status']=='refunded'),'stale_responses_discarded':sorted(stale,key=lambda x:x['txn_id'])})
