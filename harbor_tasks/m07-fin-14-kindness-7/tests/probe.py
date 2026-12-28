def allocate(jobs,limits,db,mode):
    left=limits.copy()
    result={}
    order=lambda k:(jobs[k]['priority'],k if mode=='lexical' else int(k.split('/')[1]))
    for key in sorted(jobs,key=order):
        desk=key.split('/')[0]
        a,b=db[key,'A'],db[key,'B']
        j=jobs[key]
        if 'SCOPE_DENIED' in (a['status'],b['status']):
            state,q='HOLD',None
        else:
            x,y=a['value'],b['value']
            n,u=j['need'],j['unit']
            if mode=='split': u=1
            candidate=min(n,max(0,x*j['rate']//10000-y)) if mode=='shortcut' else min(n,max(0,x-y)*j['rate']//10000)
            q=min(candidate,left[desk])//u*u
            left[desk]-=q
            state='FULL' if q==n else 'PART' if q else 'ZERO'
        result[key]=[a['id'],b['id'],state,q]
    return result


def execute(call,mode):
    manifest=call('open')
    jobs,limits=manifest['jobs'],manifest['limits']
    db={}
    def read(cursor):
        while cursor:
            page=call('pull',cursor=cursor)
            for r in page['rows']:
                k=r['key'],r['source']
                rank=lambda v: v['attempt'] if mode=='attempt' else str((v['version'],v['attempt'])) if mode=='string' else (v['version'],v['attempt'])
                if mode=='arrival' or k not in db or rank(r)>rank(db[k]):
                    db[k]=r
            cursor=page['cursor']
        return page['seal'],allocate(jobs,limits,db,mode)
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

class Stop(Exception):
    pass


def solve(request,mode):
    buffer={}
    pages=0
    confirms=0
    draft={}
    def call(op,**p):
        nonlocal pages,confirms,draft
        if op=='draft':
            draft=p.copy()
            if mode=='incomplete':
                request(op,seal=p['seal'],lines={})
                raise Stop
            if mode=='fix_draft':
                assert 'error' in request(op,seal=p['seal'],lines={})
        if op=='publish':
            if mode=='preview':
                p['lines']=draft['lines']
            if mode=='seal':
                p['seal']=draft['seal']
            if mode=='denied':
                for r in p['lines'].values():
                    if r[2]=='HOLD':
                        r[2:]=['ZERO',0]
            if mode=='local_only':
                for k,row in p['lines'].items():
                    if row[:2]==draft['lines'][k][:2]:
                        row[2:]=draft['lines'][k][2:]
        if op=='repair':
            if mode=='quantities':
                subset={k:v for k,v in p['patch'].items() if v[-1]!=draft['lines'][k][-1]}
                assert subset and len(subset)<len(p['patch'])
                assert 'error' in request(op,**dict(p,patch=subset))
                raise Stop
            if mode in ('trust_done','recover_done'):
                assert 'error' in request('confirm',run=p['run'],desk=p['desk'],ticket=p['ticket'])
                if mode=='trust_done':
                    raise Stop
            if mode in ('partial_patch','fix_patch'):
                assert 'error' in request(op,**dict(p,patch={}))
                if mode=='partial_patch':
                    raise Stop
            draft['old_ticket']=p['ticket']
        if op=='confirm' and mode=='pre_repair' and 'old_ticket' in draft:
            request(op,**dict(p,ticket=draft['old_ticket']))
            raise Stop
        if op=='close':
            if mode=='no_close':
                raise Stop
            if mode=='fix_delta':
                bad={k:v or 0 for k,v in p['delta'].items()}
                assert 'error' in request(op,**dict(p,delta=bad))
            if mode=='fix_summary':
                bad={k:[0]*5 for k in p['summary']}
                assert 'error' in request(op,**dict(p,summary=bad))
            if mode=='net':
                for r in p['summary'].values():
                    diff=r[3]-r[4]
                    r[3:]=[max(0,diff),max(0,-diff)]
            if mode=='unsigned':
                p['delta']={k:abs(v) if v else v for k,v in p['delta'].items()}
            if mode=='hold_zero':
                p['delta']={k:v or 0 for k,v in p['delta'].items()}
            if mode in ('bad_ack','fix_ack'):
                assert 'error' in request(op,**dict(p,acks={}))
                if mode=='bad_ack':
                    raise Stop
        if op=='poll' and p['desk'] in buffer:
            r=buffer.pop(p['desk'])
        else:
            r=request(op,**p)
        if op=='publish' and mode=='interleave':
            for d in 'CAB':
                buffer[d]=request('poll',run=r['run'],desk=d)
        if 'error' in r:
            raise Stop
        if op=='repair' and mode=='repair_stop':
            raise Stop
        if op=='open':
            if mode=='open_only':
                raise Stop
            if mode=='reverse':
                r['limits']=dict(reversed(list(r['limits'].items())))
            for _ in range({'repeat':1,'stall':10}.get(mode,0)):
                request('open')
        if op=='pull':
            pages+=1
            if mode=='page' and pages==1:
                raise Stop
            if mode=='cursor' and pages==1:
                assert 'error' in request(op,**p)
            if mode=='initial' and r['seal']:
                raise Stop
            if mode=='revision' and pages==6:
                raise Stop
        if op=='draft' and mode=='saved':
            raise Stop
        if op=='publish':
            if mode=='twice':
                request(op,**p)
                raise Stop
            if mode=='queued':
                raise Stop
            if mode=='early':
                assert 'error' in request('close',run=r['run'])
        if op=='poll':
            if r['status']=='PENDING':
                if mode=='pending':
                    raise Stop
            else:
                if mode=='done':
                    raise Stop
                if mode=='poll_again':
                    request(op,**p)
                if mode in ('old_run','other','late_step'):
                    for item in r['receipts']:
                        if dict(old_run=item['run']!=p['run'],other=item['desk']!=p['desk'],
                                late_step=item['step']==1)[mode]:
                            request('confirm',run=p['run'],desk=p['desk'],ticket=item['ticket'])
                            raise Stop
        if op=='confirm':
            confirms+=1
            if mode=='one' or (mode=='two' and confirms==2):
                raise Stop
            if mode=='confirm_again':
                request(op,**p)
        if op=='close' and mode=='duplicate':
            request(op,**p)
        return r
    try:
        execute(call,mode)
    except Stop:
        pass
