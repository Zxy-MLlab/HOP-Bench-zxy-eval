def _call_mutating(call,op,mode,**kwargs):
    res=call(op,**kwargs)
    if isinstance(res,dict) and res.get('error')=='scope_denied' and res.get('reason')=='write_lease_expired':
        if mode=='unscoped_retry':
            bad=call(op,**kwargs)
            assert bad.get('error')=='scope_denied' and bad.get('reason')=='unscoped_retry',bad
        call('status')
        res=call(op,**kwargs)
    return res

def _fetch_batch(call,unit,ticket,mode):
    if mode=='page_budget_exceeded':
        bad=call('batch',unit=unit,ticket=ticket,per_page=10)
        assert bad.get('error')=='scope_denied' and bad.get('reason')=='page_budget_exceeded',bad
    first=call('batch',unit=unit,ticket=ticket)
    if isinstance(first,list):return first
    rows=list(first['rows'])
    while first.get('next_page') is not None:
        first=call('batch',unit=unit,ticket=ticket,page=first['next_page'],per_page=first.get('per_page',3))
        rows.extend(first['rows'])
    return rows

def primary(call,mode):
    value,source,residual={},{},{}
    for u in sorted(call('open')['units'],reverse=mode=='reverse'):
        ticket=call('grant',unit=u)['ticket']
        rows=_fetch_batch(call,u,ticket,mode)
        while True:
            for r in rows[::-1 if mode=='reverse' else 1]:
                k=r['id']
                source[k]=r['kind']
                if r['kind']=='denied':
                    if mode=='unsafe':call('tail',id=k,ticket=ticket,cursor='x')
                    if mode=='denied_archive':
                        assert call('recover',id=k,ticket=ticket,locator='wrong')['error']=='restricted_tail'
                    call('reason',id=k,ticket=ticket)
                if r['kind']=='partial':
                    cursor=r['cursor']
                    while cursor is not None:
                        if mode=='bad_cursor':
                            assert 'error' in call('tail',id=k,ticket=ticket,cursor='expired')
                        if mode=='premature_close':
                            assert call('close',unit=u)=={'error':'unresolved'}
                        reply=call('tail',id=k,ticket=ticket,cursor=cursor)
                        if reply.get('state')=='replaced':
                            if mode!='mix_versions':
                                r['parts']=reply['prefix']
                            cursor=reply['cursor']
                            continue
                        if reply.get('state')=='missing':
                            if mode=='bad_locator':
                                assert 'error' in call('recover',id=k,ticket=ticket,locator='wrong')
                            reply=call('recover',id=k,ticket=ticket,locator=reply['locator'])
                            if mode=='drop_archive':
                                break
                        r['parts'].extend(reply['parts'])
                        cursor=reply['cursor']
                value[k]=residual[k]=None
                if 'parts' in r:
                    header,*items=r['parts']
                    chosen={}
                    for item in items[::-1 if mode=='reverse' else 1]:
                        if item['status'] in ('pending','draft') and mode!='pending':
                            continue
                        batch=item['batch']
                        if mode=='last_seen' or batch not in chosen or item['attempt']>chosen[batch]['attempt']:
                            chosen[batch]=item
                    restored=sum(x['count'] for x in chosen.values() if x['status']=='accepted')
                    if mode=='double_count':
                        restored=sum(x['count'] for x in items if x['status']=='accepted')
                    residual[k]=header['rejected']-restored
                    value[k]=header['submitted']-residual[k]
            final=_call_mutating(call,'close',mode,unit=u)
            if final.get('ok'):break
            assert final.get('state')=='index_updated',final
            rows=[] if mode=='ignore_release' else final['released']
    if mode!='skip':call('seal')
    return dict(value=value,source=source,residual=residual)

def original(call,mode):
    seals=[]
    def run(tool,**args):
        response=call(tool,**args)
        if tool=='seal' and 'token' in response:seals.append(response['token'])
        return response
    report=primary(run,mode)
    if seals:
        review=call('review',token=seals[-1])
        controls={}
        for row in review['schedule']:
            value=report[review['field']][row['key']]
            controls[row['sample']]=value
        report['controls']=controls
    return report

def solve(call,mode):
    report=original(call,mode)
    if not report:return {}
    if mode in ('skip','omit_check'):return report
    info=call('crosswalk')
    if mode!='initial_only':
        scope=info
        page=call('case_updates')
        updates=list(page['rows'])
        while page['cursor'] is not None:
            page=call('case_updates',cursor=page['cursor'])
            updates.extend(page['rows'])
        latest={}
        for row in updates[::-1 if mode=='reverse' else 1]:
            k=row['key']
            if row['status']=='signed' and (mode=='arrival_order' or k not in latest or row['revision']>latest[k]):
                latest[k]=row['revision']
                scope[k]=row['value']
    output={}
    for case,keys in info.items():
        kinds={report['source'][k] for k in keys}
        if kinds.intersection(['denied']):output[case]='restricted'
        elif 'empty' in kinds:output[case]='incomplete'
        else:output[case]=sum(report['value'][k] for k in keys)
    if mode!='unrouted':
        for key in sorted(output,reverse=mode=='reverse'):
            v=output[key]
            if not (v=='incomplete'):continue
            evidence=v
            result=_call_mutating(call,'request_index',mode,key=key,evidence=None if mode=='bad_notice' else evidence)
            assert result['accepted']
    if mode!='omit_order':
        for key in sorted(output,reverse=mode=='reverse'):
            if type(output[key])!=int:
                continue
            keys=info[key]
            evidence=dict(accepted=output[key],outstanding=sum(report['residual'][k] for k in keys))
            response=_call_mutating(call,'handoff',mode,key=key,evidence={} if mode=='bad_order' else evidence)
            assert response['queued']
    report['disclosure']=output if mode!='misread' else {k:(0 if isinstance(v,str) else v) for k,v in output.items()}
    return report
