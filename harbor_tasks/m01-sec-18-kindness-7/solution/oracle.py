import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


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


def compute(db):
    items,totals={},{}
    for key,zone in db['zones'].items():
        rows=[]
        for k,cabinet,start,end in db['loans'].values():
            if k==key:
                offset=db['clock'][cabinet]
                rows.append([max(0,start-offset),180 if end is None else min(180,end-offset)])
        cuts=[[a,b] for k,a,b,people,state in db['permits'].values()
              if k==key and state=='LIVE' and len(set(people))>=2]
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


def run(call):
    field=FieldWork()
    info = call('open')
    db = {s:{} for s in info['feeds']+['zones']}
    versions, prior = {},{}
    recalls, previous = {}, {}
    while True:
        def request(op,**args):
            for _ in range(3):
                reply = call(op,round=info['round'],**args)
                if reply.get('retryable') is True:
                    continue
                if 'error' in reply:
                    raise RuntimeError(reply)
                return reply
            raise RuntimeError(reply)
        for key,version,value in info['zones']:
            if version>versions.get(('zones',key),0):
                versions['zones',key]=version
                db['zones'][key]=value
        for feed in info['feeds']:
            while True:
                page = request('page',feed=feed)
                for key,version,value in page['rows']:
                    if version>versions.get((feed,key),0):
                        versions[feed,key] = version
                        db[feed][key] = value
                if page['closed']:
                    break
        items,totals = compute(db)
        changes = {k:v for k,v in items.items() if prior.get(k)!=v}
        withdraw = sorted(prior.keys()-items.keys())
        result = request('handoff',changes=changes,withdraw=withdraw,exposure=exposure(db,items))
        if result['state']=='UNKNOWN' and not request('lookup')['posted']:
            request('handoff',changes=changes,withdraw=withdraw,exposure=exposure(db,items))
        view=request('inspect')
        want=view['recorded']
        while view['received']!=want:
            field.absorb(view)
            diff=sorted(k for k in set(want)|set(view['received']) if want.get(k)!=view['received'].get(k))
            for key in diff:
                args=field.repair(view,key)
                reply=request('repair',**args)
                if reply.get('state')=='CONFLICT':
                    break
                assert reply.get('replayed')==key
            view=request('inspect')
        if view['received']!=want or {k:v['value'] for k,v in want.items()}!=items:
            raise RuntimeError('handover incomplete')
        for key in previous.keys() & (changes.keys() | set(withdraw)):
            old = previous[key]
            recalls[old['receipt']] = recall(old['value'],items.get(key))
        field.remember(db,view)
        previous = view['received']
        prior = items
        if view['final']:
            receipts = {k:v['receipt'] for k,v in view['received'].items()}
            if not call('deliver',items=items,totals=totals,receipts=receipts,recalls=recalls).get('filed'):
                raise RuntimeError('delivery failed')
            return
        info = request('advance')


if __name__=='__main__':
    run(call)
