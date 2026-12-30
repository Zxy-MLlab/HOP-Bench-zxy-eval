def allocate(jobs,limits,db,caps,mode):
    left,room=limits.copy(),caps.copy()
    if mode=='ignore_caps':
        room={m:sum(j['need'] for j in jobs.values()) for m in caps}
    result,unpaid={},{}
    for key,j in jobs.items():
        a,b=db[key,'A'],db[key,'B']
        if 'SCOPE_DENIED' in (a['status'],b['status']):
            result[key]=[a['id'],b['id'],'HOLD',None]
            continue
        x,y=a['value'],b['value']
        n,u=j['need'],j['unit']
        candidate=min(n,max(0,x-y)*j['rate']//10000)
        if mode=='shortcut':
            candidate=min(n,max(0,x*j['rate']//10000-y))
        if mode=='split':
            u=1
        ceiling=candidate//u*u
        protected=min(j['locked'],ceiling)
        if mode=='skip_locks':
            protected=0
        left[key.split('/')[0]]-=protected
        room[j['merchant']]-=protected
        unpaid[key]=ceiling-protected
        result[key]=[a['id'],b['id'],None,protected]

    def order(k):
        desk,num=k.split('/')
        if mode=='lexical':
            return jobs[k]['priority'],num,desk
        if mode=='desk_first':
            return desk,jobs[k]['priority'],int(num)
        if mode=='reverse_tie':
            return jobs[k]['priority'],int(num),-ord(desk)
        return jobs[k]['priority'],int(num),desk

    for key in sorted(unpaid,key=order):
        j=jobs[key]
        desk,merchant,u=key.split('/')[0],j['merchant'],j['unit']
        if mode=='split':
            u=1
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


def execute(call,mode):
    manifest=call('open')
    jobs,limits=manifest['jobs'],manifest['limits']
    caps=manifest['merchant_caps']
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
        return page['seal'],allocate(jobs,limits,db,caps,mode)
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
            if mode=='quantities' and 'old_ticket' in draft:
                subset={k:v for k,v in p['patch'].items() if v[-1]!=draft['lines'][k][-1]}
                assert not subset
                assert 'error' in request(op,**dict(p,patch=subset))
                raise Stop
            if mode=='late_stop' and 'old_ticket' in draft:
                assert 'error' in request('confirm',run=p['run'],desk=p['desk'],ticket=p['ticket'])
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
        if op=='arrears' and mode=='gross_only':
            raise Stop
        if op in ('collect','amend'):
            book=p['book']
            if mode=='wrong_adv_amount':
                book['opening']['ADV/A/1']+=1
                book['remaining']['ADV/A/1']+=1
            if mode=='invent_adv':
                book['opening']['ADV/A/3']=25
                book['remaining']['ADV/A/3']=25
        if op=='collect':
            draft['book']=p['book']
            if mode=='short_first':
                debt,key,_=book['legs'][0]
                book['legs'][0][2]-=5
                book['remaining'][debt]+=5
                book['payouts'][key]+=5
            if mode=='cross_merchant':
                book['legs'][0][1]='A/2'
            if mode=='repeat_pair':
                debt,key,amount=book['legs'][0]
                book['legs'][0:1]=[[debt,key,amount-5],[debt,key,5]]
            if mode=='bad_leg':
                book['legs'][0][0]=[]
            if mode=='rewrite_original':
                book['legs'].reverse()
            if mode=='book_only':
                raise Stop
            if mode=='net_legs':
                p['book']['legs']=sorted(p['book']['legs'])
            if mode=='protected_debit':
                p['book']['payouts']['A/1']-=5
            if mode=='omit_zero_debt':
                p['book']['remaining'].pop('R-11')
            if mode=='fix_book':
                assert 'error' in request(op,**dict(p,book={}))
        if op=='statement' and mode=='no_statement':
            raise Stop
        if op=='amend':
            if mode=='wrong_amend':
                book['legs'].reverse()
            if mode=='rewrite_cash':
                book['payouts']['A/2']-=5
            if mode=='rewrite_adv':
                book['opening']['ADV/A/1']+=1
                book['remaining']['ADV/A/1']+=1
            if mode=='rewrite_original':
                assert 'error' in request(op,**dict(p,voids=list(reversed(p['voids']))))
            if mode=='void_retained':
                p['voids'].append(next(r for r in draft['book']['legs'] if r in book['legs']))
            if mode=='stale_book':
                p['book']=draft['book']
            if mode=='net_voids':
                p['voids']=[]
            if mode=='wrong_void_order':
                p['voids'].reverse()
            if mode=='partial_void':
                p['voids'][0][-1]-=1
            if mode=='fix_voids':
                assert 'error' in request(op,**dict(p,voids=[]))
            if mode=='same_totals':
                p['book']['payouts']=draft['book']['payouts']
            if mode=='old_revision':
                p['revision']=p['batch']
        if op=='archive':
            if mode=='omit_archive':
                raise Stop
            if mode in ('wrong_archive','fix_archive'):
                assert 'error' in request(op,**dict(p,archive='unrelated'))
                if mode=='wrong_archive':
                    raise Stop
        if op=='close':
            if mode in ('wrong_adv_amount','invent_adv'):
                p['clearing']['A'][4]+=1 if mode=='wrong_adv_amount' else 25
            if mode=='omit_merchants':
                p.pop('merchants')
            if mode in ('bad_merchant','fix_merchant','merchant_net','merchant_hold','merchant_type'):
                bad={k:list(v) for k,v in p['merchants'].items()}
                row=next(iter(bad.values()))
                if mode=='merchant_net':
                    net=row[4]-row[5]
                    row[4:]=[max(net,0),max(-net,0)]
                elif mode=='merchant_hold':
                    row[5]-=draft['lines']['C/1'][-1]
                elif mode=='merchant_type':
                    row[0]=float(row[0])
                elif mode=='fix_merchant':
                    row.pop()
                else:
                    row[1]+=1
                if mode in ('fix_merchant','merchant_type'):
                    assert 'error' in request(op,**dict(p,merchants=bad))
                    if mode=='merchant_type':
                        raise Stop
                else:
                    p['merchants'].update(bad)
            if mode=='wrong_ticket':
                p['ticket']=p['run']
            if mode in ('wrong_carry','fix_carry'):
                bad={k:list(v) for k,v in p['clearing'].items()}
                bad['A'][-1],bad['B'][-1]=bad['B'][-1],bad['A'][-1]
                if mode=='fix_carry':
                    bad['A'][-1]=-1
                    assert 'error' in request(op,**dict(p,clearing=bad))
                else:
                    p['clearing'].update(bad)
            if mode=='no_close':
                raise Stop
            if mode=='fix_delta':
                bad=dict(p['delta'])
                bad[next(iter(bad))]=False
                assert 'error' in request(op,**dict(p,delta=bad))
            if mode=='fix_summary':
                bad={'A':[0]*5}
                assert 'error' in request(op,**dict(p,summary=bad))
            if mode=='net':
                for r in p['summary'].values():
                    diff=r[3]-r[4]
                    r[3:]=[max(0,diff),max(0,-diff)]
            if mode=='unsigned':
                p['delta'].update({k:abs(v) if v else v for k,v in p['delta'].items()})
            if mode=='hold_zero':
                p['delta'].update({k:v or 0 for k,v in p['delta'].items()})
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
        if op in ('collect','amend') and mode=='blocked_repost':
            assert 'error' in request(op,**p)
        if op=='arrears':
            if mode=='wrong_advance':
                r['advance_bps']=dict.fromkeys(r['advance_bps'],5500)
            if mode=='ignore_advance':
                r['advance_bps']=dict.fromkeys(r['advance_bps'],0)
            if mode=='no_debit_cap':
                r['debit_caps']=dict.fromkeys(r['debit_caps'],99999)
            if mode=='reverse_routes':
                r['routes']={d:list(reversed(route)) for d,route in r['routes'].items()}
            if mode=='no_step':
                r['debit_units']=dict.fromkeys(r['debit_units'],1)
            if mode=='old_payment':
                r['payments']=list({x['id']:x for x in r['payments']}.values())
            if mode=='reverse_history':
                r['debts'].reverse()
                r['payments'].reverse()
        if op=='statement' and r['status']=='REOPENED' and mode=='ignore_reopen':
            raise Stop
        if op=='amend' and mode=='unverified_amend':
            assert 'error' in request('close',run=p['run'],ticket='V-'+r['batch'])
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
