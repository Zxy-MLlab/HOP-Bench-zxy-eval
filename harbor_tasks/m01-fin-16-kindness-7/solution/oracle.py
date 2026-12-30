import sys
from pathlib import Path
public = Path(__file__).resolve().parents[1]/'environment/public'
sys.path.insert(0,str(public if public.exists() else Path('/workspace/public')))
from api import call


def compute(db):
    paid,items,totals = {},{},{}
    for key,n,state in db['paid'].values():
        if state=='POSTED':
            paid[key] = paid.get(key,0)+n
    for merchant,(gross,held) in db['funds'].items():
        left = max(0,gross-held)
        start = left
        for day,key,n in sorted((day,key,n) for key,(m,day,n,s) in db['claims'].items()
                                if m==merchant and s=='OPEN'):
            need = n-paid.get(key,0)
            if need>0:
                assigned = min(left,need)
                items[key] = [merchant,assigned,need-assigned]
                left -= assigned
        totals[merchant] = [start-left,left]
    return items,totals


def recall(old,new):
    return max(0,old[1]-(new[1] if new else 0))


def run(call):
    info = call('open')
    db = {s:{} for s in info['feeds']}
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
        result = request('handoff',changes=changes,withdraw=withdraw)
        if result['state']=='UNKNOWN' and not request('lookup')['posted']:
            request('handoff',changes=changes,withdraw=withdraw)
        view = request('inspect')
        want,have = view['recorded'],view['received']
        if have!=want:
            for k in sorted(set(want)|set(have)):
                if want.get(k)!=have.get(k):
                    request('repair',key=k)
            view = request('inspect')
        if view['received']!=want or {k:v['value'] for k,v in want.items()}!=items:
            raise RuntimeError('handover incomplete')
        for key in previous.keys() & (changes.keys() | set(withdraw)):
            old = previous[key]
            recalls[old['receipt']] = recall(old['value'],items.get(key))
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
