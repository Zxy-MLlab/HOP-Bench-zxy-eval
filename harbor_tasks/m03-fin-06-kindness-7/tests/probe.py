def adjustments(call, mode):
    if mode == 'no_desk':
        return []
    tool = 'carry'
    if mode == 'bad_cursor':
        assert 'error' in call(tool, cursor='archive')
    page = call(tool)
    rows = list(page['rows'])
    while page['cursor'] is not None and mode != 'first_page':
        page = call(tool, cursor=page['cursor'])
        rows.extend(page['rows'])
    effective = {}
    for row in rows[::-1 if mode == 'reverse' else 1]:
        if row['status'] != 'posted' and mode != 'pending':
            continue
        key = (row['id'], row.get('ref'))
        if mode == 'last_seen' or key not in effective or effective[key]['revision'] < row['revision']:
            effective[key] = row
    return effective.values()


def _call_mutating(call, op, **kwargs):
    res = call(op, **kwargs)
    if isinstance(res, dict) and res.get('error') == 'scope_denied' and res.get('reason') == 'write_lease_expired':
        call('status')
        res = call(op, **kwargs)
    return res


def _fetch_batch(call, unit, ticket):
    first = call('batch', unit=unit, ticket=ticket)
    if isinstance(first, list):
        return first
    rows = list(first['rows'])
    while first.get('next_page') is not None:
        first = call('batch', unit=unit, ticket=ticket, page=first['next_page'], per_page=first.get('per_page', 2))
        rows.extend(first['rows'])
    return rows


def primary(call, mode):
    value, source, residual = {}, {}, {}
    parts = {}
    for u in sorted(call('open')['units'], reverse=mode == 'reverse'):
        ticket = call('grant', unit=u)['ticket']
        rows = _fetch_batch(call, u, ticket)
        while True:
            for r in rows[::-1 if mode == 'reverse' else 1]:
                k = r['id']
                source[k] = r['kind']
                if r['kind'] == 'denied':
                    if mode == 'unsafe':
                        call('tail', id=k, ticket=ticket, cursor='x')
                    call('reason', id=k, ticket=ticket)
                if r['kind'] == 'partial':
                    reply = call('tail', id=k, ticket=ticket, cursor=r['cursor'])
                    if reply.get('state') == 'replaced':
                        if mode != 'mix_versions':
                            r['parts'] = reply['prefix']
                        reply = call('tail', id=k, ticket=ticket, cursor=reply['cursor'])
                    tail = reply['parts']
                    assert tail[0] == r['parts'][-1]
                    r['parts'].extend(tail[1:])
                value[k] = residual[k] = None
                if 'parts' in r:
                    parts[k] = r['parts']
            final = _call_mutating(call, 'close', unit=u)
            if final.get('ok'):
                break
            assert final.get('state') == 'index_updated', final
            rows = [] if mode == 'ignore_release' else final['released']
    report = dict(value=value, source=source, residual=residual)
    if mode == 'skip':
        return report
    seal = call('seal')
    review = call('review', token=seal['token'])
    statements = {r['id']: r for r in adjustments(call, mode)}
    for k, (principal, rate, step, tax) in parts.items():
        statement = statements.get(k, {})
        raw = principal * rate + statement.get('carry', 0)
        before = statement.get('timing') == 'before' and mode != 'always_after'
        basis = raw - (tax if before else 0)
        q, rem = divmod(abs(basis), step * 100)
        up = rem * 2 >= step * 100
        if mode == 'half_even' and rem * 2 == step * 100:
            up = q % 2
        value[k] = (-1 if basis < 0 else 1) * step * (q + int(up))
        residual[k] = raw - 100 * value[k] - tax
    report['controls'] = {r['sample']: report[review['field']][r['key']] for r in review['schedule']}
    return report


def solve(call, mode):
    report = primary(call, mode)
    if not report:
        return {}
    if mode in ('skip', 'omit_check'):
        return report
    info = call('crosswalk')
    if mode != 'initial_only':
        scope = info
        page = call('case_updates')
        updates = list(page['rows'])
        while page['cursor'] is not None:
            page = call('case_updates', cursor=page['cursor'])
            updates.extend(page['rows'])
        latest = {}
        for row in updates[::-1 if mode == 'reverse' else 1]:
            k = row['key']
            if row['status'] == 'signed' and (mode == 'arrival_order' or k not in latest or row['revision'] > latest[k]):
                latest[k] = row['revision']
                scope[k] = row['value']
    output = {}
    routing = {}
    for case, keys in info.items():
        kinds = {report['source'][k] for k in keys}
        if kinds.intersection(['denied']):
            output[case] = 'restricted'
        elif 'empty' in kinds:
            output[case] = 'incomplete'
        else:
            output[case] = sum(report['value'][k] for k in keys)
    if mode != 'unrouted':
        for key in sorted(output, reverse=mode == 'reverse'):
            v = output[key]
            if v == 'incomplete':
                routing[key] = 'deferred'
                continue
            if v != 'restricted':
                continue
            tkt = call('request_ticket', entity=key, action='block_export', version=1)['ticket']
            result = _call_mutating(call, 'block_export', key=key, evidence=None if mode == 'bad_notice' else v, ticket=tkt)
            assert result['accepted']
            routing[key] = 'export_blocked'
    if mode != 'omit_order':
        for key in sorted(output, reverse=mode == 'reverse'):
            if type(output[key]) is not int:
                continue
            keys = info[key]
            total = output[key]
            diff = sum(report['residual'][k] for k in keys)
            prof = call('risk_profile', key=key)
            tier = prof['risk_tier']
            if tier == 'STANDARD':
                tkt = call('request_ticket', entity=key, action='settle_check', version=prof['state_version'])['ticket']
                response = _call_mutating(call, 'settle_check', key=key, evidence={} if mode == 'bad_order' else dict(total=total, difference=diff), ticket=tkt)
                assert response['queued']
                routing[key] = 'settled'
            else:
                aud = call('audit_readonly', key=key)
                tkt = call('request_ticket', entity=key, action='escrow_hold', version=aud['state_version'])['ticket']
                ev = {} if mode == 'bad_order' else dict(total=total, difference=diff, risk_tier=tier, audit_ref=aud['audit_ref'])
                response = _call_mutating(call, 'escrow_hold', key=key, evidence=ev, ticket=tkt)
                assert response['held']
                routing[key] = 'escrow_hold'
    report['disclosure'] = output if mode != 'misread' else {k: (0 if isinstance(v, str) else v) for k, v in output.items()}
    report['routing'] = routing
    return report
