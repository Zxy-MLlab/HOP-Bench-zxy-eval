def compute(db, mode=''):
    items, totals = {}, {}
    for key, (drawing, rev, holder, n) in db['issues'].items():
        if rev not in db['notice'][drawing]:
            continue
        balance = {holder: n}
        for lot, src, dst, q, sigs in db['moves'].values():
            threshold = 2 if dst == 'SHRED' and mode != 'shortcut' else 1
            if lot != key or sigs < threshold or (mode == 'single' and src != holder):
                continue
            balance[src] = balance.get(src, 0) - q
            if dst not in ('STORE', 'SHRED'):
                balance[dst] = balance.get(dst, 0) + q
        live = {k: v for k, v in balance.items() if v > 0}
        if live:
            items[key] = live
            totals[drawing] = totals.get(drawing, 0) + sum(live.values())
    return items, totals


def recall(old, new):
    return {g: q - (new or {}).get(g, 0) for g, q in old.items() if q > (new or {}).get(g, 0)}


def solve(call, mode=''):
    if mode == 'nop':
        return
    info = call('open')
    state = {s: {} for s in info['feeds']}
    revisions, prior = {}, {}
    for _ in range({'repeat': 1, 'stall': 12}.get(mode, 0)):
        call('open')
    recalls, previous = {}, {}
    while True:
        r = info['round']
        def request(op, **kwargs):
            for _ in range(3):
                res = call(op, round=r, **kwargs)
                if res.get('retryable') is True:
                    continue
                return res
            return res
        if mode == 'blocked':
            premature = request('advance')
            assert 'error' in premature
        queue = info['feeds'][::(-1 if mode == 'reverse' else 1)]
        while queue:
            feed = queue.pop(0)
            if feed in state:
                page = request('page', feed=feed)
                if mode == 'idle' and not page['rows']:
                    return
                for key, version, value in page['rows']:
                    if mode == 'arrival' or version > revisions.get((feed, key), 0):
                        revisions[feed, key] = version
                        state[feed][key] = value
                if not page['closed']:
                    queue.insert(len(queue) if mode == 'interleave' else 0, feed)
                elif mode == 'history':
                    request('page', feed=feed)
        items, totals = compute(state, mode)
        if mode == 'freeze' and r > 1:
            items = prior.copy()
        changes = {k: v for k, v in items.items() if prior.get(k) != v}
        withdraw = sorted(prior.keys() - items.keys())
        def send():
            return request('handoff', changes=changes, withdraw=withdraw)
        result = send()
        if 'error' in result and mode in ('arrival', 'freeze', 'single', 'shortcut'):
            return
        if result.get('state') == 'UNKNOWN':
            if mode == 'blind':
                send()
            if mode == 'timeout':
                return
            if not request('lookup')['posted']:
                result = send()
                assert result.get('state') == 'POSTED'
        else:
            assert result.get('state') == 'POSTED', result
        if mode == 'posted':
            return
        view = request('inspect')
        want, have = view['recorded'], view['received']
        diff = sorted(k for k in set(want) | set(have) if want.get(k) != have.get(k))
        if diff:
            if mode == 'no_repair':
                return
            for key in diff[::-1] if mode == 'reverse' else diff:
                repaired = request('repair', key=key)
                assert repaired.get('replayed') == key
            if mode == 'no_confirm' and view['final']:
                return
            view = request('inspect')
            assert view['received'] == want
        for key in previous.keys() & (changes.keys() | set(withdraw)):
            old = previous[key]
            recalls[old['receipt']] = recall(old['value'], items.get(key))
        previous = view['received']
        prior = items
        if mode == 'early':
            return
        if view['final']:
            break
        info = request('advance')
    if mode == 'no_file':
        return
    receipts = {k: v['receipt'] for k, v in view['received'].items()}
    report = dict(items=items, totals=totals, receipts=receipts, recalls=recalls)
    if mode == 'corrected':
        rejected = call('deliver', **dict(report, receipts={}))
        assert 'error' in rejected
    if mode == 'fix_total':
        assert 'error' in call('deliver', **dict(report, totals={}))
    if mode == 'fix_unwind':
        assert 'error' in call('deliver', **dict(report, recalls={k: None for k in recalls}))
    if mode == 'latest_only':
        report['recalls'] = {k: recalls[k] for k in list(recalls)[-1:]}
    if mode == 'no_history':
        report['recalls'] = {}
    if mode == 'ignore_unwind':
        report['recalls'] = {k: None for k in recalls}
    if mode == 'stale':
        report['receipts'] = {}
    if mode == 'bad_total':
        report['totals'] = {}
    if mode == 'wrong':
        report['items'] = {}
    if mode == 'extra':
        report['items']['foreign'] = 1
    reply = call('deliver', **report)
    if mode in ('stale', 'no_history', 'latest_only', 'ignore_unwind', 'bad_total', 'wrong', 'extra'):
        assert 'error' in reply
        return
    assert reply['filed']
    if mode == 'duplicate':
        call('deliver', **report)
