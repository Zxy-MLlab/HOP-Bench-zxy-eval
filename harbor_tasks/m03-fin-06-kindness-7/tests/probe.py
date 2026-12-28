def adjustments(call,mode):
    if mode=='no_desk':
        return []
    tool='carry'
    if mode=='bad_cursor':
        assert 'error' in call(tool,cursor='archive')
    page=call(tool)
    rows=list(page['rows'])
    while page['cursor'] is not None and mode!='first_page':
        page=call(tool,cursor=page['cursor'])
        rows.extend(page['rows'])
    effective={}
    for row in rows[::-1 if mode=='reverse' else 1]:
        if row['status']!='posted' and mode!='pending':
            continue
        key=(row['id'],row.get('ref'))
        if mode=='last_seen' or key not in effective or effective[key]['revision']<row['revision']:
            effective[key]=row
    return effective.values()

def primary(call,mode):
    value,source,residual={},{},{}
    parts={}
    for u in sorted(call('open')['units'],reverse=mode=='reverse'):
        ticket=call('grant',unit=u)['ticket']
        rows=call('batch',unit=u,ticket=ticket)
        while True:
            for r in rows[::-1 if mode=='reverse' else 1]:
                k=r['id']
                source[k]=r['kind']
                if r['kind']=='denied':
                    if mode=='unsafe':call('tail',id=k,ticket=ticket,cursor='x')
                    call('reason',id=k,ticket=ticket)
                if r['kind']=='partial':
                    reply=call('tail',id=k,ticket=ticket,cursor=r['cursor'])
                    if reply.get('state')=='replaced':
                        if mode!='mix_versions':
                            r['parts']=reply['prefix']
                        reply=call('tail',id=k,ticket=ticket,cursor=reply['cursor'])
                    tail=reply['parts']
                    assert tail[0]==r['parts'][-1]
                    r['parts'].extend(tail[1:])
                value[k]=residual[k]=None
                if 'parts' in r:
                    parts[k]=r['parts']
            final=call('close',unit=u)
            if final.get('ok'):break
            assert final.get('state')=='index_updated',final
            rows=[] if mode=='ignore_release' else final['released']
    report=dict(value=value,source=source,residual=residual)
    if mode=='skip':
        return report
    seal=call('seal')
    review=call('review',token=seal['token'])
    statements={r['id']:r for r in adjustments(call,mode)}
    for k,(principal,rate,step,tax) in parts.items():
        statement=statements.get(k,{})
        raw=principal*rate+statement.get('carry',0)
        before=statement.get('timing')=='before' and mode!='always_after'
        basis=raw-(tax if before else 0)
        q,rem=divmod(abs(basis),step*100)
        up=rem*2>=step*100
        if mode=='half_even' and rem*2==step*100:
            up=q%2
        value[k]=(-1 if basis<0 else 1)*step*(q+int(up))
        residual[k]=raw-100*value[k]-tax
    report['controls']={r['sample']:report[review['field']][r['key']] for r in review['schedule']}
    return report

def solve(call,mode):
    report=primary(call,mode)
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
            if not (v=='restricted'):continue
            evidence=v
            result=call('block_export',key=key,evidence=None if mode=='bad_notice' else evidence)
            assert result['accepted']
    if mode!='omit_order':
        for key in sorted(output,reverse=mode=='reverse'):
            if type(output[key])!=int:continue
            keys=info[key]
            evidence=dict(total=output[key],difference=sum(report['residual'][k] for k in keys))
            response=call('settle_check',key=key,evidence={} if mode=='bad_order' else evidence)
            assert response['queued']
    report['disclosure']=output if mode!='misread' else {k:(0 if isinstance(v,str) else v) for k,v in output.items()}
    return report
