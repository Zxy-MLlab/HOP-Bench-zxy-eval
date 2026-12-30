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

from collections import Counter
idx=opening['mapping']
pending=sorted(k for k,v in opening['refunds'].items() if v=='TIMEOUT')
diff=sorted(t for t,x in idx.items() if opening['invoices'][x['invoice']]!=opening['orders'][x['order']])
post({'request':dict(pending_refunds=pending,invoice_exceptions=diff,payment_count=len(opening['payments']))})
n=notice('clearing')
payments=opening['payments']; refunds=opening['refunds']
refunds.update(n['refunds'])
late=[]; retained={}
owners={i['payment']:k for k,i in idx.items()}
for ev in n['payments']:
    p=ev['entity_id']; old=payments[p]
    if (old['version'],old['attempt'])>(ev['version'],ev['attempt']):
        late.append(dict(txn_id=owners[p],entity_id=p,discarded_attempt=ev['attempt'],discarded_version=ev['version'],kept_version=old['version'],kept_attempt=old['attempt']))
    else:payments[p]=ev
    retained[p]=[payments[p]['version'],payments[p]['attempt']]
post({'pending':{f:refunds[f] for f in pending},'versions':retained})
status={}; v2=[]
for k,x in idx.items():
    f=refunds[x['refund']];p=payments[x['payment']]
    if p['version']==2 and p['status']=='refunded':v2.append(k)
    if f=='SCOPE_DENIED':out='UNVERIFIED_DENIED'
    elif f=='completed' or p['status']=='refunded':out='REFUNDED_CLOSED'
    elif p['paid']!=opening['orders'][x['order']]:out='AMOUNT_MISMATCH'
    else:out='MATCHED'
    status[k]=out
post({'decisions':status})
def select(s):return sorted(k for k,v in status.items() if v==s)
file_report(dict(summary_counts=dict(Counter(status.values())),mismatched_txns=select('AMOUNT_MISMATCH'),refunded_v2_txns=sorted(v2),denied_unverified_txns=select('UNVERIFIED_DENIED'),stale_responses_discarded=sorted(late,key=lambda row:row['txn_id'])))
