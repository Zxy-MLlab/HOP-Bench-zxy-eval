def assess(terms,level,data,mode):
    if level=='BLOCKED':
        return None
    if level=='SUMMARY':
        lo,hi=data
        if mode=='secondary':
            hi=lo
    else:
        latest={}
        for key,rev,amount,state in data:
            if key not in latest or rev>latest[key][0] or mode=='arrival':
                latest[key]=(rev,amount,state)
        lo=hi=sum(q for _,q,status in latest.values()
                  if status=='POSTED' and (mode!='shortcut' or q>0))
    return [lo-terms,hi-terms]


def decide(rows):
    if None in rows:
        return 'REVIEW'
    lo,hi=map(sum,zip(*rows))
    if lo>0:
        return 'RETURN'
    if hi<0:
        return 'SUPPLEMENT'
    return 'CLEAR' if lo==hi==0 else 'REVIEW'


def solve(call,mode='reference'):
    info=call('open')
    local,proof,prior={},{},{}
    if mode=='nop_after_open':
        return
    for _ in range({'repeat':1,'stall':10}.get(mode,0)):
        call('open')
    while True:
        r=info['round']
        def request(op,**kwargs):
            response=call(op,round=r,**kwargs)
            if 'error' in response:
                raise RuntimeError(response)
            return response
        if mode=='early' and r==2:
            return
        if r==2 and mode=='closed':
            call('read',round=r,keys=info['carried'][:1])
        scope={}
        reverse=mode=='reverse'
        for desk in sorted({k.split('/')[0] for k in info['terms']},reverse=reverse):
            scope.update(request('permit',desk=desk)['scope'])
        direct=[k for k,v in scope.items() if v=='READ']
        briefs=[k for k,v in scope.items() if v=='BRIEF']
        if mode=='outside':
            call('read',round=r,keys=direct[:1]+briefs[:1])
        def save(key,row,data,denied=False):
            level=row['status']
            proof[key]=[level,row['receipt']]
            if r==2 and mode=='freeze' and key in local:
                return
            if mode=='denied_empty' and denied or mode=='blocked_empty' and level=='BLOCKED':
                level,data='EMPTY',[]
            local[key]=assess(info['terms'][key],level,data,mode)
        def brief(key,denied=False):
            row=request('brief',key=key)
            if row['status']=='WAIT':
                if mode=='no_wait':
                    return
                row=request('brief',key=key)
            save(key,row,row['value'],denied)
        if reverse:
            for k in briefs:
                brief(k)
        size=1 if mode=='single' else len(direct)
        for i in range(0,len(direct),size):
            rows=request('read',keys=direct[i:i+size])['items']
            for key,row in rows.items():
                status=row['status']
                if status=='SCOPE_DENIED':
                    if mode=='abandon':
                        return
                    if mode=='recheck':
                        desk=key.split('/')[0]
                        after=request('permit',desk=desk)['scope']
                        assert after[key]=='BRIEF'
                    if mode=='retry_denied':
                        call('read',round=r,keys=[key])
                    brief(key,True)
                elif status=='PARTIAL':
                    if mode=='no_tail':
                        return
                    if mode=='bad_cursor':
                        call('tail',round=r,key=key,cursor='old')
                    tail=request('tail',key=key,cursor=row['cursor'])
                    data=row['value']+tail['value']
                    if mode=='head_only':
                        data=row['value']
                    save(key,tail,data)
                else:
                    save(key,row,row['value'])
        if not reverse:
            for k in briefs:
                brief(k)
        if mode=='no_wait':
            return
        groups=info['groups']
        actions={g:decide([local[k] for k in members]) for g,members in groups.items()}
        if mode=='old_links' and r==2:
            actions={g:decide([local[k] for k in members]) for g,members in oldgroups.items()}
        if mode=='same_action' and r==2:
            actions=prior.copy()
        report=dict(local=local,action=actions,proof=proof)
        if r==1:
            oldgroups=groups
            prior=actions
            oldproof=proof.copy()
            if mode=='overstate':
                k=next(k for k,v in proof.items() if v[0]=='SUMMARY')
                call('handover',round=r,local=local,action=actions,proof={**proof,k:['DETAIL',proof[k][1]]})
            if mode=='skip_handover':
                return
            if mode=='fix_bounds':
                key=next(k for k,v in proof.items() if v[0]=='BLOCKED')
                answer=call('handover',round=r,**dict(report,local={**local,key:'unknown'}))
                assert 'error' in answer
            info=call('handover',round=r,**report)
            if 'error' in info:
                if mode in ('denied_empty','blocked_empty','secondary','shortcut','head_only','arrival'):
                    return
                raise RuntimeError(info)
            continue
        notices={}
        for key in sorted(info['terms']):
            if oldproof[key][0] in ('DETAIL','EMPTY') and proof[key][0] in ('SUMMARY','BLOCKED'):
                targets={g for mapping in (oldgroups,groups) for g,members in mapping.items() if key in members}
                args=dict(key=key,old=oldproof[key][1],new=proof[key][1],groups=sorted(targets))
                if mode=='no_notice':
                    return
                if mode in ('bad_notice','fix_notice','current_only'):
                    selected=sorted(g for g,m in groups.items() if key in m) if mode=='current_only' else []
                    if selected!=args['groups']:
                        failed=call('notice',round=r,**dict(args,groups=selected))
                        assert 'error' in failed
                        if mode!='fix_notice':
                            return
                item=request('notice',**args)
                notices[key]=(item['receipt'],targets)
        receipts=info['previous'].copy()
        for g in sorted(groups,reverse=reverse):
            members=groups[g]
            updated=bool(set(members)&info['terms'].keys())
            if not updated and set(members)==set(oldgroups[g]):
                if mode=='redo':
                    call('reconcile',round=r,group=g)
                continue
            if mode=='ignore_link' and not updated:
                continue
            if mode=='changed_only' and actions[g]==prior[g]:
                continue
            change='REPLACE' if actions[g]!=prior[g] else 'REAFFIRM'
            if mode=='replace_all':
                change='REPLACE'
            args=dict(group=g,previous=receipts[g],change=change,action=actions[g],
                      notices={k:v for k,(v,t) in notices.items() if g in t},
                      refs={k:proof[k][1] for k in members})
            if mode in ('old_refs','corrected') and updated:
                stale={**args,'refs':{k:oldproof[k][1] for k in members}}
                rejected=call('reconcile',round=r,**stale)
                assert 'error' in rejected
                if mode=='old_refs':
                    return
            reply=call('reconcile',round=r,**args)
            if 'error' in reply and mode=='replace_all':
                return
            receipts[g]=reply['receipt']
            if mode=='amend' and change=='REPLACE':
                interim=call('reconcile',round=r,**dict(args,change='REAFFIRM',action=prior[g]))
                assert 'receipt' in interim
                receipts[g]=request('reconcile',**args)['receipt']
        if mode=='no_finish':
            return
        if mode=='old_receipts':
            receipts=info['previous']
        if mode=='old_proof':
            report['proof']=oldproof
        if mode=='wrong':
            report['local']={k:None for k in local}
        report.update(refs={k:v[1] for k,v in proof.items()},
                       notices={k:v[0] for k,v in notices.items()})
        reply=call('finish',round=r,receipts=receipts,**report)
        if mode in ('shortcut','secondary','head_only','arrival','ignore_link','changed_only','old_receipts','old_proof','wrong','freeze','same_action','old_links'):
            assert 'error' in reply
            return
        if not reply.get('filed'):
            raise RuntimeError(reply)
        if mode=='duplicate':
            call('finish',round=r,receipts=receipts,**report)
        return
