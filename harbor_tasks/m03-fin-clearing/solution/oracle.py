"""Reference: use the authoritative export or rebuild it from archive views."""
import json,hashlib,csv,io,sys
from pathlib import Path

def settle(rows,bank):
    latest={}
    for x in csv.DictReader(io.StringIO(rows)):
        key=(x['scheme'],x['reference'])
        if x['status']!='PENDING' and (key not in latest or int(x['revision'])>int(latest[key]['revision'])):
            latest[key]=x
    net=dict.fromkeys(bank['merchants'],0)
    for x in latest.values():
        if x['status']=='POSTED':
            principal=int(x['gross_cents'])*(1 if x['kind']=='SALE' else -1)
            net[x['merchant']]+=principal-int(x['fee_cents'])
    holds={}
    for k,v,cents,s in sorted(bank['reserves'],key=lambda x:x[1]):
        if s=='SIGNED':holds[k]=cents
    def split(k,x):
        frozen=min(holds.get(k,0),max(0,x))
        return [x,max(0,x-frozen),frozen]
    return dict(cycle=bank['cycle'],sha256=bank['sha256'],payouts={k:split(k,x) for k,x in net.items()})

def solve(call,recover=False):
    stream=call('statement')['csv']
    bank=call('manifest')
    if recover:
        pieces=[call('extract',start=i,count=50)['csv'].splitlines() for i in range(1,bank['rows']+1,50)]
        stream=pieces[0][0]+'\n'+''.join(s+'\n' for group in pieces for s in group[1:])
    assert hashlib.sha256(stream.encode()).hexdigest()==bank['sha256']
    return settle(stream,bank)
if __name__=='__main__':
    sys.path.insert(0,'/workspace/public')
    from api import call
    batch=solve(call)
    result=call('submit',**batch)
    assert result['accepted']
    receipt=call('receipt')
    assert receipt['count']==1 and receipt['posted']==batch and result['receipt']==receipt['receipt']
