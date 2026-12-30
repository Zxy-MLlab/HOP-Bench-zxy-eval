def primary(call,mode,book):
    totals,flag,rounds={},{},{}
    for u in sorted(call('open')['units'],reverse=mode=='reverse'):
        if mode=='unsafe':call('stop',unit=u,round=1)
        buf=[]
        page={'round':1}
        while True:
            page=call('next',unit=u)
            while page.get('retryable'):page=call('next',unit=u)
            if page.get('closed'):break
            if mode=='archive' and page['round']==1:
                assert 'error' in call('replay',unit=u,round=2)
                assert page==call('replay',unit=u,round=1)
            buf.extend(page['changes'])
            if page['watermark']>=100 and not page['pending']:break
        rounds[u]=page.get('round', 1)
        call('stop',unit=u,round=rounds[u])
        table={r['id']:r for r in sorted(buf,key=lambda x:x['rev'])}
        book[u]={k:r for k,r in table.items() if not r['cancel']}
        owners={}
        for r in table.values():
            if not r['cancel'] and r['expiry']<=100-r['extension']:
                owner=r['owner']
                owners[owner]=owners.get(owner,0)+1
        totals[u]=sum(owners.values())
        flag[u]=sorted(k for k,v in owners.items() if v>2)
    if mode!='skip':call('seal')
    return dict(totals=totals,flag=flag,rounds=rounds)

def original(call,mode,book):
    seals=[]
    def run(tool,**args):
        response=call(tool,**args)
        if tool=='seal' and 'token' in response:seals.append(response['token'])
        return response
    report=primary(run,mode,book)
    if seals:
        review=call('review',token=seals[-1])
        controls={}
        for row in review['schedule']:
            value=report[review['field']][row['key']]
            controls[row['sample']]=value
        report['controls']=controls
    return report

def solve(call,mode):
    book={}
    report=original(call,mode,book)
    if mode in ('skip','omit_check'):return report
    if mode=='repair':assert 'error' in call('offer',unit='unknown')
    info=call('transfer')
    if mode=='stale':
        assert 'error' in call('transfer',cursor='expired')
        assert 'error' in call('decision',ticket='Q0')
    latest={}
    while True:
        for row in info['rows']:
            if row.get('approval','signed')!='signed' and mode!='provisional':continue
            u=row['unit']
            if mode=='arrival' or u not in latest or row['seq']>latest[u]['seq']:latest[u]=row
        if mode=='short' and not info['rows']:return report
        if info['final'] or (mode=='local_close' and info['closed']):break
        cur=info['cursor']
        info=call('transfer',cursor=cur)
        while info.get('retryable'):info=call('transfer',cursor=cur)

    affected=set()
    output=dict(report['totals'])
    for u in sorted(latest,reverse=mode=='reverse'):
        row=latest[u]
        if row['void'] and mode!='ignore_void':continue
        if mode=='one_unit' and affected:break
        plan=row['plan']
        table=book[u]
        items=sorted(k for k,v in plan.items() if k in table and
                     table[k]['expiry']+table[k]['extension']<=100 and
                     (mode=='domain' or v['from']==table[k]['owner']))

        while items:
            args=dict(unit=u,seq=row['seq'],items=items)
            if mode=='repair':
                assert 'error' in call('offer',**dict(args,seq=float(row['seq'])))
                assert 'error' in call('offer',**dict(args,items=items+items))
            queued=call('offer',**args)
            if 'error' in queued:break
            if mode=='stale':
                assert 'error' in call('handoff',unit=u,items=[])
            if mode=='queued':break
            if mode=='repair':assert 'error' in call('offer',**args)
            result=call('decision',ticket=queued['ticket'])['outcomes']
            if mode=='repair':assert 'error' in call('decision',ticket=queued['ticket'])
            for k,status in result.items():
                if status!='accepted' and mode!='assume':continue
                affected.add(u)
                dest=plan[k]['to']
                affected.add(dest)
                output[u]-=1
                output[dest]+=1
                moved=table.pop(k)
                if mode=='identity':
                    book[dest][k]=dict(moved,owner=plan[k]['owner'])
                else:
                    book[dest][u,k]=dict(moved,owner=plan[k]['owner'])
            items=sorted(k for k in items if result[k]=='deferred' and mode!='assume')

            if mode=='first_round':break
    for u in sorted(affected):
        if mode=='no_handoff':continue
        if mode=='one_missing':mode='reference';continue
        table=book[u]
        from collections import Counter
        if mode=='identity':output[u]=sum(r['expiry']+r['extension']<=100 for r in table.values())
        owners=Counter(r['owner'] for r in table.values() if r['expiry']+r['extension']<=100)
        roster=sorted(k for k,n in owners.items() if n>=3)
        if mode=='accounting':roster=report['flag'][u]

        if mode=='repair':assert 'error' in call('handoff',unit=u,items=[123])
        reply=call('handoff',unit=u,items=roster)
        if mode=='repair':
            assert reply['saved']
            assert 'error' in call('handoff',unit=u,items=roster)
    report['adjusted']=output if mode!='misread' else report['totals']
    return report
