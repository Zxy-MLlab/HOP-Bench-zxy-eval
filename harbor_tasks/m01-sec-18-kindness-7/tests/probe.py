def spans(rows):
    result=[]
    for a,b in sorted(rows):
        if b<=a:
            continue
        if result and result[-1][1]>=a:
            result[-1][1]=max(b,result[-1][1])
        else:
            result.append([a,b])
    return result


def subtract(rows,cuts):
    for left,right in cuts:
        rows=[[x,y] for a,b in rows for x,y in ((a,min(b,left)),(max(a,right),b)) if x<y]
    return rows


def compute(db, mode=''):
    items,totals={},{}
    for key,zone in db['zones'].items():
        rows=[]
        for k,cabinet,start,end in db['loans'].values():
            if k==key:
                offset=0 if mode=='single' else db['clock'][cabinet]
                rows.append([max(0,start-offset),180 if end is None else min(180,end-offset)])
        cuts=[[a,b] for k,a,b,people,state in db['permits'].values()
              if k==key and state=='LIVE' and len(people if mode=='shortcut' else set(people))>=2]
        gaps=[[a,b] for a,b in subtract(spans(rows),spans(cuts)) if b-a>=5]
        if gaps:
            items[key]=gaps
            stats=totals.setdefault(zone,[0,0,0])
            stats[0]+=1
            for a,b in gaps:
                stats[1]+=b-a
                stats[2]=max(stats[2],b-a)
    return items,totals


def recall(old,new):
    return sum(b-a for a,b in subtract(old,new or []))


def exposure(db,items):
    # Count each flagged permit separately, only within reportable gaps.
    return {ref:sum(max(0,min(b,end)-max(a,start)) for a,b in items.get(key,[]))
            for ref,(key,start,end,people,status) in db['permits'].items()
            if status=='LIVE' and len(set(people))<2}


class FieldWork:
    def __init__(self):
        self.archive={}
        self.orders={}
        self.history=[]
        self.notices={}
        self.reported={}
    def remember(self,db,view):
        import copy
        self.history.append((copy.deepcopy(db),view['recorded']))

    def retro(self,key):
        result={}
        for r,(db,book) in enumerate(self.history,1):
            snapshot={k:v.copy() for k,v in db.items()}
            for _,target,feed,k,value,status in self.notices.values():
                if target==r and status=='LIVE':
                    snapshot[feed][k]=value
            items,_=compute(snapshot)
            old=book.get(key,{})
            ref=old.get('receipt',f'new/{r}/{key}')
            before=old.get('value',[])
            after=items.get(key,[])
            low,high=result.setdefault(ref,([],[]))
            low.extend(subtract(after,before))
            high.extend(subtract(before,after))
        delta={}
        previous=self.reported.get(key,{})
        for ref in result.keys()|previous.keys():
            pair=tuple(spans(v) for v in result.get(ref,([],[])))
            result[ref]=pair
            row=[]
            for new,old in zip(pair,previous.get(ref,([],[]))):
                row.extend([subtract(new,old),subtract(old,new)])
            if any(row):
                delta[ref]=row
        self.reported[key]=result
        return delta



    def absorb(self,view):
        for desk,ref,v,*data in view.get('notices',[]):
            if data[-1]!='DRAFT' and v>self.notices.get((desk,ref),(-1,))[0]:
                self.notices[desk,ref]=(v,*data)
        for row in view['recorded'].values():
            self.archive[row['receipt']]=row['value']
        for k,slot,v,ref,a,b,state in view.get('actions',[]):
            if state!='DRAFT' and v>self.orders.get((k,slot),(-1,))[0]:
                self.orders[k,slot]=(v,ref,a,b,state)

    def repair(self,view,key):
        args=dict(key=key,base=view['received'].get(key,{}).get('receipt'))
        if 'epoch' in view:
            old=spans([[max(a,x),min(b,y)] for (k,_),(_,ref,a,b,status) in self.orders.items()
                       if k==key and status=='DONE' for x,y in self.archive[ref]])
            now=view['recorded'].get(key,{}).get('value',[])
            new=subtract(now,old)
            args.update(epoch=view['epoch'],redress=self.retro(key),split=[new,subtract(now,new),subtract(old,now)])
        return args


def solve(call, mode=''):
    if mode=='nop':
        return
    short={}
    field=FieldWork()
    info = call('open')
    state = {s:{} for s in info['feeds']+['zones']}
    revisions, prior = {},{}
    for _ in range({'repeat':1,'stall':12}.get(mode,0)):
        call('open')
    recalls, previous = {}, {}
    while True:
        r = info['round']
        def request(op,**kwargs):
            for _ in range(3):
                res = call(op,round=r,**kwargs)
                if res.get('retryable') is True:
                    continue
                return res
            return res
        if mode=='blocked':
            premature = request('advance')
            assert 'error' in premature
        for key,version,value in info['zones']:
            if version>revisions.get(('zones',key),0):
                revisions['zones',key]=version
                state['zones'][key]=value
        queue = info['feeds'][::(-1 if mode=='reverse' else 1)]
        while queue:
            feed = queue.pop(0)
            if feed in state:
                page = request('page',feed=feed)
                if mode=='idle' and not page['rows']:
                    return
                for key,version,value in page['rows']:
                    if mode=='arrival' or version>revisions.get((feed,key),0):
                        revisions[feed,key] = version
                        state[feed][key] = value
                if not page['closed']:
                    queue.insert(len(queue) if mode=='interleave' else 0,feed)
                elif mode=='history':
                    request('page',feed=feed)
        items, totals = compute(state,'shortcut' if mode=='matched_wrong' else mode)
        if mode=='freeze' and r>1:
            items = prior.copy()
        changes = {k:v for k,v in items.items() if prior.get(k)!=v}
        withdraw = sorted(prior.keys()-items.keys())
        audit=exposure(state,items)
        if mode in ('shortcut','matched_wrong','omit_exposure','fix_exposure') and r==1:
            bad=request('handoff',changes=changes,withdraw=withdraw,exposure=audit if mode=='matched_wrong' else {})
            assert 'error' in bad
            if mode!='fix_exposure':
                return
        if mode in ('drop_regular','restore_regular') and r==1:
            partial=changes.copy()
            del partial['K2']
            assert 'error' in request('handoff',changes=partial,withdraw=withdraw,exposure=audit)
            if mode=='drop_regular':
                return
        def send():
            return request('handoff',changes=changes,withdraw=withdraw,exposure=audit)
        result = send()
        if 'error' in result and mode in ('arrival','freeze','single'):
            return
        if result.get('state')=='UNKNOWN':
            if mode=='blind':
                send()
            if mode=='timeout':
                return
            if not request('lookup')['posted']:
                result = send()
                assert result.get('state')=='POSTED'
        else:
            assert result.get('state')=='POSTED', result
        if mode=='posted':
            return
        view=request('inspect')
        want=view['recorded']
        while view['received']!=want:
            field.absorb(view)
            diff=sorted(k for k in set(want)|set(view['received']) if want.get(k)!=view['received'].get(k))
            if mode=='no_repair':
                return
            if mode=='reverse':
                diff.reverse()
            for key in diff:
                import copy
                saved_reports=copy.deepcopy(field.reported)
                args=field.repair(view,key)
                if args.get('redress') and mode in ('no_retro','fix_retro'):
                    assert 'error' in request('repair',**dict(args,redress={}))
                    if mode=='no_retro':
                        return
                if 'epoch' in args and mode in ('dirty','fix_dirty'):
                    assert 'error' in request('repair',**dict(args,split=[[],[],[]]))
                    if mode=='dirty':
                        return
                if 'epoch' in args and r==3 and mode=='lose_prior':
                    saved=field.orders; field.orders={}
                    field.absorb(view)
                    field.reported=saved_reports
                    partial=field.repair(view,key)
                    field.orders=saved
                    if partial!=args:
                        assert 'error' in request('repair',**partial)
                        return
                reply=request('repair',**args)
                if reply.get('state')=='CONFLICT':
                    if mode=='stale_desk':
                        assert 'error' in request('repair',**args)
                        return
                    break
                assert reply.get('replayed')==key
            else:
                if mode=='no_confirm' and view['final']:
                    return
            view=request('inspect')
        for key in previous.keys() & (changes.keys() | set(withdraw)):
            old = previous[key]
            recalls[old['receipt']] = recall(old['value'],items.get(key))
            if mode in ('net','fix_net'):
                length=lambda spans:sum(b-a for a,b in spans)
                short[old['receipt']]=max(0,length(old['value'])-length(items.get(key,[])))
        field.remember(state,view)
        previous = view['received']
        prior = items
        if mode=='early':
            return
        if view['final']:
            break
        info = request('advance')
    if mode=='no_file':
        return
    receipts = {k:v['receipt'] for k,v in view['received'].items()}
    report = dict(items=items,totals=totals,receipts=receipts,recalls=recalls)
    if mode=='corrected':
        rejected = call('deliver',**dict(report,receipts={}))
        assert 'error' in rejected
    if mode in ('net','fix_net'):
        assert short!=recalls
        assert 'error' in call('deliver',**dict(report,recalls=short))
        if mode=='net':
            return
    if mode=='latest_only':
        report['recalls'] = {k:recalls[k] for k in list(recalls)[-1:]}
    if mode=='no_history':
        report['recalls'] = {}
    if mode=='ignore_unwind':
        report['recalls'] = {k:None for k in recalls}
    if mode=='stale':
        report['receipts'] = {}
    if mode=='fix_total':
        assert call('deliver',**dict(report,totals={})).get('error')=='check current zone totals'
    if mode=='bad_total':
        report['totals'] = {}
    if mode=='wrong':
        report['items'] = {}
    if mode=='extra':
        report['items']['foreign'] = 1
    reply = call('deliver',**report)
    if mode in ('arrival','freeze') and reply.get('filed'):
        return
    if mode in ('stale','ignore_unwind','bad_total','arrival','freeze','no_history','latest_only','wrong','extra'):
        assert 'error' in reply
        return
    assert reply['filed']
    if mode=='duplicate':
        call('deliver',**report)
