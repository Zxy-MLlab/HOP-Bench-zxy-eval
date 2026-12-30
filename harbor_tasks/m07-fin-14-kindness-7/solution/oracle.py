import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


def allocate(jobs,limits,db,caps):
    left,room=limits.copy(),caps.copy()
    result,unpaid={},{}
    for key,j in jobs.items():
        a,b=db[key,'A'],db[key,'B']
        if 'SCOPE_DENIED' in (a['status'],b['status']):
            result[key]=[a['id'],b['id'],'HOLD',None]
            continue
        x,y=a['value'],b['value']
        n,u=j['need'],j['unit']
        candidate=min(n,max(0,x-y)*j['rate']//10000)
        ceiling=candidate//u*u
        protected=min(j['locked'],ceiling)
        left[key.split('/')[0]]-=protected
        room[j['merchant']]-=protected
        unpaid[key]=ceiling-protected
        result[key]=[a['id'],b['id'],None,protected]

    def order(k):
        desk,num=k.split('/')
        return jobs[k]['priority'],int(num),desk

    for key in sorted(unpaid,key=order):
        j=jobs[key]
        desk,merchant,u=key.split('/')[0],j['merchant'],j['unit']
        extra=min(unpaid[key],left[desk],room[merchant])//u*u
        left[desk]-=extra
        room[merchant]-=extra
        q=result[key][3]+extra
        result[key][2:]=['FULL' if q==j['need'] else 'PART' if q else 'ZERO',q]
    return result


def merchant_summary(jobs,caps,initial,final):
    result={}
    for merchant,cap in caps.items():
        keys=[k for k,j in jobs.items() if j['merchant']==merchant]
        amounts={k:final[k][3] or 0 for k in keys}
        change=[amounts[k]-(initial[k][3] or 0) for k in keys]
        locked=sum(jobs[k]['locked'] for k in keys)
        protected=sum(min(jobs[k]['locked'],amounts[k]) for k in keys)
        used=sum(amounts.values())
        result[merchant]=[protected,locked-protected,used,cap-used,
                          sum(q for q in change if q>0),-sum(q for q in change if q<0)]
    return result


def recover(history,jobs,initial,final):
    payments={p['id']:p for p in sorted(history['payments'],key=lambda p:p['version'])}
    origins={}
    balances={}
    for item in sorted(history['debts'],key=lambda d:(d['period'],d['serial'])):
        debt=item['id']
        origins[debt]=item['key']
        balances[debt]=item['principal']-sum(p['amount'] for p in payments.values()
                                             if p['state']=='POSTED' and p['debt']==debt)
    inputs={}
    payouts={}
    by_region={}
    for key in sorted(jobs,key=lambda k:(k.split('/')[0],int(k.split('/')[1]))):
        desk=key.split('/')[0]
        by_region[desk,jobs[key]['merchant']]=key
        q=final[key][3]
        old=initial[key][3] or 0
        locked=jobs[key]['locked']
        sent=(old-min(locked,old))*history['advance_bps'][desk]//10000
        protected=min(q or 0,locked)
        gross=(q or 0)-protected
        if sent>gross:
            origins['ADV/'+key]=key
            balances['ADV/'+key]=sent-gross
        inputs[key]=max(0,gross-sent)
        payouts[key]=None if q is None else protected+inputs[key]
    opening=balances.copy()
    ledger={d:[0,0,0,amount,0] for d,amount in history['debit_caps'].items()}
    legs=[]
    for case,origin in origins.items():
        source=origin.split('/')[0]
        for d in [source,*history['routes'][source]]:
            key=by_region[d,jobs[origin]['merchant']]
            unit=history['debit_units'][d]
            n=min(balances[case],ledger[d][3],inputs[key])//unit*unit
            if n:
                legs.append([case,key,n])
                ledger[d][int(d!=source)]+=n
                ledger[d][3]-=n
                inputs[key]-=n
                payouts[key]-=n
                balances[case]-=n
        ledger[source][4]+=balances[case]
    for k,val in payouts.items():
        ledger[k.split('/')[0]][2]+=val or 0
    return dict(opening=opening,remaining=balances,legs=legs,payouts=payouts),ledger


def clear(call,run,acks,jobs,initial,final):
    history=call('arrears',run=run,acks=acks)
    book,clearing=recover(history,jobs,initial,final)
    batch=call('collect',run=run,snapshot=history['snapshot'],book=book)['batch']
    check=call('statement',run=run,batch=batch)
    assert check['batch']==batch and check['book']==book
    voids=[]
    if check['status']=='REOPENED':
        history=dict(history,payments=history['payments']+check['payments'])
        revised,clearing=recover(history,jobs,initial,final)
        voids=[r for r in book['legs'][::-1] if r not in revised['legs']]
        batch=call('amend',run=run,batch=batch,revision=check['revision'],voids=voids,book=revised)['batch']
        book=revised
        check=call('statement',run=run,batch=batch)
    assert check['status']=='POSTED' and check['batch']==batch
    assert check['book']==book and check['voids']==voids
    return check['ticket'],clearing


def solve(call):
    manifest=call('open')
    jobs,limits=manifest['jobs'],manifest['limits']
    caps=manifest['merchant_caps']
    db={}
    def read(cursor):
        while cursor:
            page=call('pull',cursor=cursor)
            for r in page['rows']:
                k=r['key'],r['source']
                rank=lambda v:(v['version'],v['attempt'])
                if k not in db or rank(r)>rank(db[k]):
                    db[k]=r
            cursor=page['cursor']
        return page['seal'],allocate(jobs,limits,db,caps)
    first,initial=read(manifest['cursor'])
    saved=call('draft',seal=first,lines=initial)
    second,final=read(saved['cursor'])
    run=call('publish',seal=second,draft=saved['draft'],lines=final)['run']
    acks={}
    for desk in limits:
        packet=call('poll',run=run,desk=desk)
        while packet['status']=='PENDING':
            packet=call('poll',run=run,desk=desk)
        active=max((r for r in packet['receipts'] if r['run']==run and r['desk']==desk),key=lambda r:r['step'])
        expected={k:v for k,v in final.items() if k.split('/')[0]==desk}
        patch={k:v for k,v in expected.items() if active['lines'][k]!=v}
        while patch:
            queued=call('repair',run=run,desk=desk,ticket=active['ticket'],patch=patch)
            assert queued['status']=='QUEUED'
            updated=call('poll',run=run,desk=desk)
            latest=max((r for r in updated['receipts'] if r['run']==run and r['desk']==desk),key=lambda r:r['step'])
            assert latest['step']>active['step']
            active=latest
            patch={k:v for k,v in expected.items() if active['lines'][k]!=v}
        assert active['state']=='DONE' and active['lines']==expected
        acks[desk]=call('confirm',run=run,desk=desk,ticket=active['ticket'])['ack']
    ticket,clearing=clear(call,run,acks,jobs,initial,final)
    delta={}
    summary={d:[0,limit,0,0,0] for d,limit in limits.items()}
    for k,row in final.items():
        old,new=initial[k][-1],row[-1]
        totals=summary[k.split('/')[0]]
        if new is None:
            totals[2]+=1
        else:
            totals[0]+=new
            totals[1]-=new
        delta[k]=None if old is None or new is None else new-old
        if delta[k]:
            totals[3 if delta[k]>0 else 4]+=abs(delta[k])
    merchants=merchant_summary(jobs,caps,initial,final)
    filing=dict(run=run,acks=acks,delta=delta,summary=summary,merchants=merchants,ticket=ticket,clearing=clearing)
    result=call('close',**filing)
    assert result['status']=='CLOSED' and result['archive']
    record=call('archive',run=run,archive=result['archive'])
    assert record==dict(filing,archive=result['archive'])


if __name__=='__main__':
    solve(call)
