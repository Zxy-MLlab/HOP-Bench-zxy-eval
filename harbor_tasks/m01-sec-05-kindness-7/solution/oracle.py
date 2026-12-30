from collections import Counter
from pathlib import Path
import sys

public = Path(__file__).resolve().parents[1] / 'environment/public'
sys.path.insert(0, str(public if public.exists() else Path('/workspace/public')))
from api import call


def solve():
    meta = call('open')
    book = {u:{} for u in meta['units']}
    rounds = {}
    while len(rounds) < len(book):
        for u,table in book.items():
            if u in rounds:
                continue
            page = call('next', unit=u)
            while page.get('retryable'):
                page = call('next', unit=u)
            for r in page['changes']:
                if r['rev'] > table.get(r['id'], {}).get('rev', -1):
                    table[r['id']] = r
            if page['watermark'] >= 100 and not page['pending']:
                result = call('stop', unit=u, round=page['round'])
                if result['ok']:
                    rounds[u] = page['round']
    token = call('seal')['token']
    audit = call('review', token=token)
    book = {u:{k:r for k,r in table.items() if not r['cancel']} for u,table in book.items()}

    def snapshot():
        totals, flags = {}, {}
        for u,table in book.items():
            owners = Counter(r['owner'] for r in table.values() if r['expiry']+r['extension']<=100)
            totals[u] = sum(owners.values())
            flags[u] = sorted(k for k,n in owners.items() if n>=3)
        return totals, flags

    totals, flags = snapshot()
    report = dict(totals=totals, flag=flags, rounds=rounds)
    report['controls'] = {r['sample']:report[audit['field']][r['key']] for r in audit['schedule']}

    plans = {}
    page = call('transfer')
    while True:
        for row in page['rows']:
            u = row['unit']
            if row.get('approval','signed')=='signed' and row['seq'] > plans.get(u, {}).get('seq', -1):
                plans[u] = row
        if page['final']:
            break
        cursor_last = page['cursor']
        page = call('transfer', cursor=cursor_last)
        while page.get('retryable'):
            page = call('transfer', cursor=cursor_last)

    # Queue independent units together. Apply accepted changes only after all decisions.
    todo, accepted = {}, {}
    for u,row in plans.items():
        if row['void']:
            continue
        plan = row['plan']
        table = book[u]
        accepted[u] = []
        todo[u] = sorted(k for k,v in plan.items() if k in table and table[k]['owner']==v['from']
                         and table[k]['expiry']+table[k]['extension']<=100)

    while any(todo.values()):
        tickets = {}
        for u,pool in todo.items():
            if not pool:
                continue
            items = pool
            tickets[u] = call('offer', unit=u, seq=plans[u]['seq'], items=items)['ticket']
        for u,ticket in tickets.items():
            outcomes = call('decision', ticket=ticket)['outcomes']
            accepted[u].extend(k for k,v in outcomes.items() if v=='accepted')
            todo[u] = sorted(k for k,v in outcomes.items() if v=='deferred')

    affected = {u for u,keys in accepted.items() if keys}
    for u,keys in accepted.items():
        for k in keys:
            move = plans[u]['plan'][k]
            affected.add(move['to'])
            book[move['to']][u,k] = dict(book[u].pop(k), owner=move['owner'])
    report['adjusted'], rosters = snapshot()
    for u in sorted(affected):
        if not call('handoff', unit=u, items=rosters[u])['saved']:
            raise RuntimeError('handoff failed')
    if call('file', report=report)['receipt']!=1 or call('status')['count']!=1:
        raise RuntimeError('unexpected filing count')


if __name__ == '__main__':
    solve()
