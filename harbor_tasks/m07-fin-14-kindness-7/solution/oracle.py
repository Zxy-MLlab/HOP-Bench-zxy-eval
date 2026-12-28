import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


def allocate(jobs,limits,db):
    left=limits.copy()
    result={}
    order=lambda k:(jobs[k]['priority'],int(k.split('/')[1]))
    for key in sorted(jobs,key=order):
        desk=key.split('/')[0]
        a,b=db[key,'A'],db[key,'B']
        j=jobs[key]
        if 'SCOPE_DENIED' in (a['status'],b['status']):
            state,q='HOLD',None
        else:
            x,y=a['value'],b['value']
            n,u=j['need'],j['unit']
            candidate=min(n,max(0,x-y)*j['rate']//10000)
            q=min(candidate,left[desk])//u*u
            left[desk]-=q
            state='FULL' if q==n else 'PART' if q else 'ZERO'
        result[key]=[a['id'],b['id'],state,q]
    return result


def solve(call):
    manifest=call('open')
    jobs,limits=manifest['jobs'],manifest['limits']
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
        return page['seal'],allocate(jobs,limits,db)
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
        if patch:
            queued=call('repair',run=run,desk=desk,ticket=active['ticket'],patch=patch)
            assert queued['status']=='QUEUED'
            updated=call('poll',run=run,desk=desk)
            latest=max((r for r in updated['receipts'] if r['run']==run and r['desk']==desk),key=lambda r:r['step'])
            assert latest['step']>active['step']
            active=latest
        assert active['state']=='DONE' and active['lines']==expected
        acks[desk]=call('confirm',run=run,desk=desk,ticket=active['ticket'])['ack']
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
    result=call('close',run=run,acks=acks,delta=delta,summary=summary)
    assert result['status']=='CLOSED' and result['archive']


if __name__=='__main__':
    solve(call)
