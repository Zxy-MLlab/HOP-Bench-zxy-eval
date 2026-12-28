def measure(rows,mode):
    intervals=[]
    for row,patched in rows:
        if row['reason']=='TEST' and mode!='excluded':
            continue
        if row['reason']=='MOVE' and not patched:
            continue
        start=row['start']
        factor=15 if row['unit']=='BLOCK' and mode!='unit' else 1
        intervals.append((start,start+row['duration']*factor))
    merged=[]
    for start,end in sorted(intervals):
        if merged and mode!='shortcut' and (start<merged[-1][1] or
                (mode!='secondary' and start==merged[-1][1])):
            merged[-1][1]=max(merged[-1][1],end)
        else:
            merged.append([start,end])
    lengths=[b-a for a,b in merged]
    total,longest=sum(lengths),max(lengths,default=0)
    return [total,longest,int(total>=1900 or longest>=150)]


def aggregate(items,mode):
    need=[k for k,v in items.items() if v[2]]
    roster=list(items) if len(need)>=2 and mode!='cascade' else need
    return [sum(v[0] for v in items.values()),len(need),sorted(roster)]


def report(book,owners,patch,mode):
    index={k:[] for members in owners.values() for k in members}
    for v,row in book.values():
        if row['state']!='POSTED' and not (mode=='draft' and row['state']=='DRAFT'):
            continue
        matches=False
        if patch and mode!='v1':
            lo,hi=patch['days']
            matches=(row['owner'] in patch['owners'] and lo<=row['day']<=hi)
            if row['day'] in patch['protected'].get(row['owner'],()):
                matches=False
            if mode=='global':
                matches=True
            if mode=='new_only' and v in ('V1','V2','V3','V4'):
                matches=False
        index[row['owner']].append((row,matches))
    items={k:measure(rows,mode) for k,rows in index.items()}
    groups={g:aggregate({k:items[k] for k in members},mode) for g,members in owners.items()}
    return items,groups


def audits(book,owners,items,groups,prior):
    return {
        'downtime_merge': {k:v[:2] for k,v in items.items()},
        'dispatch_verify': {g:v[2] for g,v in groups.items()},
    }


def solve(call,mode='reference'):
    info=call('open')
    owners=info['groups']
    book,stamps={},{}
    notices={}
    reverse=mode=='reverse'
    if mode=='open_only':
        return
    for r in (1,2):
        volumes=info['volumes']
        for v in sorted(volumes,reverse=reverse):
            response=call('read',volume=v)
            stamps[v]=response['stamp']
            notices[v]=response['addenda']
            rows=response['rows']
            if mode=='excerpt':
                rows=[x for x in rows if x['owner']!='A/1']+call('excerpt',volume=v,owner='A/1')['rows']
            if mode=='partial':
                rows=rows[:len(rows)//2]
            for row in rows:
                if row['state']=='DRAFT' and mode!='draft':
                    continue
                key=row['owner']+'/'+row['id']
                if mode=='short_key':
                    key=row['id']
                if mode=='ignore_void' and row['state']=='VOID':
                    continue
                if key not in book or row['rev']>book[key][1]['rev'] or mode=='arrival':
                    book[key]=(v,row)
        if mode=='no_snapshot':
            return
        if mode=='bad_stamps':
            failed=call('snapshot',round=r,stamps={},items={},groups={})
            assert 'error' in failed
        patch=None if r==1 else info['patch']
        if mode=='anchor':
            anchor=call('anchor')
            patch=anchor['patch']
        if patch:
            exemptions={}
            if mode=='anchor':
                notices=anchor['addenda']
            for source,notes in notices.items():
                for owner,num,state,a,b in notes:
                    if state=='SIGNED' and (owner not in exemptions or num>exemptions[owner][0]):
                        exemptions[owner]=(num,source,range(a,b+1))
            if mode=='forget_note':
                exemptions={}
            patch['protected']={k:v[2] for k,v in exemptions.items()}
        items,groups=report(book,owners,patch,mode)
        if mode=='repair_rollup':
            error=call('snapshot',round=r,items=items,groups={**groups,'A':[0,0,[]]},stamps=stamps)
            assert 'error' in error
        info=call('snapshot',round=r,items=items,groups=groups,stamps=stamps)
        if 'error' in info:
            if mode in ('cascade','shortcut') and 'rollup' in info['error']:
                return
            raise RuntimeError(info)
        if mode=='early' and r==1:
            return
    old_items,old_groups=items,groups
    if mode=='no_letter':
        return
    if mode in ('reread','full_scan'):
        for v in list(stamps)[:1 if mode=='reread' else 8]:
            call('read',volume=v)
    receipts={}
    for g in sorted(info['letters'],reverse=reverse):
        rows=call('letter',group=g)['rows']
        evidence={}
        exceptions={}
        for row in rows:
            key=row['owner']+'/'+row['id']
            owner=row['owner']
            if (key in book and book[key][1]['rev']==row['rev'] and owner in patch['owners']
                    and patch['days'][0]<=row['day']<=patch['days'][1]
                    and row['day'] in patch['protected'].get(owner,())):
                num,source,_=exemptions[owner]
                exceptions[key]=[source,num]
            if key not in book:
                return
            v,previous=book[key]
            apply=row['rev']==previous['rev']
            evidence[key]=[v,previous['rev'],previous['state'],'APPLY' if apply else 'SKIP']
            if mode=='blind':
                evidence[key][-1]='APPLY'
            if mode=='late_source':
                evidence[key][0]='V8'
            if apply and mode!='no_fix' and not (mode=='no_restore' and previous['state']=='VOID'):
                book[key]=(v,row)
        items,groups=report(book,owners,patch,mode)
        subset={k:items[k] for k in owners[g]}
        changed=sorted(k for k in subset if subset[k]!=old_items[k])
        status='KEEP' if groups[g]==old_groups[g] else 'REPLACE'
        args=dict(group=g,proof=evidence,exceptions=exceptions,items=subset,summary=groups[g],changed=changed,status=status)
        if mode=='omit_exception':
            args['exceptions']={}
        if mode=='repair_exception' and exceptions:
            returned=call('certify',**dict(args,exceptions={}))
            assert 'error' in returned
        if mode=='replace_all':
            args['status']='REPLACE'
        if mode=='bad_change':
            args['changed']=['invalid']
        if mode=='no_proof':
            args['proof']={}
        if mode=='repair':
            bad=call('certify',**dict(args,proof={}))
            assert 'error' in bad
        if mode=='skip_group':
            continue
        reply=call('certify',**args)
        if 'error' in reply:
            if mode in ('replace_all','blind','arrival','late_source','bad_change','no_proof','partial','draft','ignore_void','cascade','shortcut','forget_note','omit_exception'):
                return
            if mode!='reference':
                return
            raise RuntimeError(reply)
        receipts[g]=reply['receipt']
        if mode=='one_letter':
            return
    for op,values in audits(book,owners,items,groups,old_groups).items():
        if mode=='bad_audit':
            assert 'error' in call(op,values={})
            return
        if 'error' in call(op,values=values):
            return
    if mode=='no_finish':
        return
    if mode=='bad_receipts':
        receipts={}
    if mode=='stale':
        items,groups=old_items,old_groups
    if mode=='fix_final':
        rejected=call('finish',stamps=stamps,items=items,groups=groups,receipts={})
        assert 'error' in rejected
    reply=call('finish',stamps=stamps,items=items,groups=groups,receipts=receipts)
    if mode in ('skip_group','bad_receipts','stale'):
        assert 'error' in reply
        return
    if not reply.get('filed'):
        raise RuntimeError(reply)
    if mode=='duplicate':
        call('finish',stamps=stamps,items=items,groups=groups,receipts=receipts)
