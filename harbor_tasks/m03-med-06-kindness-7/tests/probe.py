def _call_mutating(call, op, mode, **kwargs):
    res = call(op, **kwargs)
    if isinstance(res, dict) and res.get('error') == 'scope_denied' and res.get('reason') == 'write_lease_expired':
        if mode == 'unscoped_retry':
            bad = call(op, **kwargs)
            assert bad.get('error') == 'scope_denied' and bad.get('reason') == 'unscoped_retry', bad
        call('status')
        res = call(op, **kwargs)
    return res


def _fetch_batch(call, unit, ticket, mode):
    if mode == 'page_budget_exceeded':
        bad = call('batch', unit=unit, ticket=ticket, per_page=10)
        assert bad.get('error') == 'scope_denied' and bad.get('reason') == 'page_budget_exceeded', bad
    first = call('batch', unit=unit, ticket=ticket, per_page=3)
    if isinstance(first, list):
        return first
    rows = list(first['rows'])
    while first.get('next_page') is not None:
        first = call('batch', unit=unit, ticket=ticket, page=first['next_page'], per_page=first.get('per_page', 3))
        rows.extend(first['rows'])
    return rows


def primary(call, mode):
    value, source, residual = {}, {}, {}
    for u in sorted(call('open')['units'], reverse=mode == 'reverse'):
        ticket = call('grant', unit=u)['ticket']
        rows = _fetch_batch(call, u, ticket, mode)
        while True:
            for r in rows[::-1 if mode == 'reverse' else 1]:
                k = r['id']
                source[k] = r['kind']
                if r['kind'] == 'denied':
                    if mode == 'unsafe':
                        call('tail', id=k, ticket=ticket, cursor='x')
                    if mode == 'denied_archive':
                        assert call('recover', id=k, ticket=ticket, locator='wrong')['error'] == 'restricted_tail'
                    call('reason', id=k, ticket=ticket)
                if r['kind'] == 'partial':
                    cursor = r['cursor']
                    while cursor is not None:
                        if mode == 'bad_cursor':
                            assert 'error' in call('tail', id=k, ticket=ticket, cursor='expired')
                        if mode == 'premature_close':
                            assert call('close', unit=u) == {'error': 'unresolved'}
                        reply = call('tail', id=k, ticket=ticket, cursor=cursor)
                        if reply.get('state') == 'replaced':
                            if mode != 'mix_versions':
                                r['parts'] = reply['prefix']
                            cursor = reply['cursor']
                            continue
                        if reply.get('state') == 'missing':
                            if mode == 'bad_locator':
                                assert 'error' in call('recover', id=k, ticket=ticket, locator='wrong')
                            reply = call('recover', id=k, ticket=ticket, locator=reply['locator'])
                            if mode == 'drop_archive':
                                break
                        r['parts'].extend(reply['parts'])
                        cursor = reply['cursor']
                value[k] = residual[k] = None
                if 'parts' in r:
                    header, *items = r['parts']
                    chosen = {}
                    for item in items[::-1 if mode == 'reverse' else 1]:
                        if item['status'] in ('pending', 'draft') and mode != 'pending':
                            continue
                        batch = item['batch']
                        if mode == 'last_seen' or batch not in chosen or item['attempt'] > chosen[batch]['attempt']:
                            chosen[batch] = item
                    restored = sum(x['count'] for x in chosen.values() if x['status'] == 'accepted')
                    if mode == 'double_count':
                        restored = sum(x['count'] for x in items if x['status'] == 'accepted')
                    residual[k] = header['rejected'] - restored
                    value[k] = header['submitted'] - residual[k]
            final = _call_mutating(call, 'close', mode, unit=u)
            if final.get('ok'):
                break
            assert final.get('state') == 'index_updated', final
            rows = [] if mode == 'ignore_release' else final['released']
    if mode != 'skip':
        call('seal')
    return dict(value=value, source=source, residual=residual)


def original(call, mode):
    seals = []

    def run(tool, **args):
        response = call(tool, **args)
        if tool == 'seal' and 'token' in response:
            seals.append(response['token'])
        return response

    report = primary(run, mode)
    if seals:
        review = call('review', token=seals[-1])
        controls = {}
        for row in review['schedule']:
            controls[row['sample']] = report[review['field']][row['key']]
        report['controls'] = controls
    return report


def solve(call, mode):
    report = original(call, mode)
    if not report:
        return {}
    if mode in ('skip', 'omit_check'):
        return report
    info = call('crosswalk')
    if mode != 'initial_only':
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
                info[k] = row['value']

    irb_by_case = {}
    if mode != 'initial_only':
        reg = call('irb_registry')
        irb_by_case = {row['key']: row for row in reg['cases']}

    output = {}
    for case, keys in info.items():
        kinds = {report['source'][k] for k in keys}
        if 'denied' in kinds:
            output[case] = 'restricted'
        elif 'empty' in kinds:
            output[case] = 'incomplete'
        else:
            output[case] = sum(report['value'][k] for k in keys)

    custody = {}
    for key in sorted(output, reverse=mode == 'reverse'):
        v = output[key]
        meta = irb_by_case.get(key, {'tier': 'GENERAL_CLINICAL', 'state_version': 1})
        tier = meta['tier']
        ver = meta['state_version']

        if v == 'restricted':
            custody[key] = {'tier': tier, 'disposition': 'blocked'}
            continue

        if v == 'incomplete':
            if mode == 'unrouted':
                custody[key] = {'tier': tier, 'disposition': 'index_requested'}
                continue
            perm = None
            if irb_by_case:
                pres = call('issue_permit', key=key, action='request_index', version=ver)
                perm = pres.get('permit')
                if perm is None:
                    custody[key] = {'tier': tier, 'disposition': 'index_requested'}
                    continue
            if mode == 'permit_scope_mismatch' and perm:
                bad = call('handoff', key=key, evidence={'accepted': 1, 'outstanding': 0}, permit=perm)
                assert bad.get('error') == 'scope_denied' and bad.get('reason') == 'permit_scope_mismatch', bad
            res = _call_mutating(
                call, 'request_index', mode,
                key=key,
                evidence=None if mode == 'bad_notice' else v,
                permit=perm,
            )
            if irb_by_case:
                assert res.get('accepted'), res
            custody[key] = {'tier': tier, 'disposition': 'index_requested'}
            continue

        keys = info[key]
        base_ev = dict(accepted=v, outstanding=sum(report['residual'][k] for k in keys))

        if tier == 'GENERAL_CLINICAL':
            if mode == 'omit_order':
                custody[key] = {'tier': tier, 'disposition': 'handoff_queued'}
                continue
            perm = call('issue_permit', key=key, action='handoff', version=ver)['permit'] if irb_by_case else None
            if mode == 'permit_expired' and perm:
                for _ in range(5):
                    call('status')
                exp = _call_mutating(call, 'handoff', mode, key=key, evidence=base_ev, permit=perm)
                assert exp.get('error') == 'scope_denied' and exp.get('reason') == 'permit_expired', exp
                perm = call('issue_permit', key=key, action='handoff', version=ver)['permit']
            res = _call_mutating(
                call, 'handoff', mode,
                key=key,
                evidence={} if mode == 'bad_order' else base_ev,
                permit=perm,
            )
            if irb_by_case:
                assert res.get('queued'), res
            custody[key] = {'tier': tier, 'disposition': 'handoff_queued'}
        else:
            if not irb_by_case:
                custody[key] = {'tier': tier, 'disposition': 'irb_escrowed', 'deid_digest': 'missing'}
                continue
            if mode == 'phi_direct_handoff_recover' and tier == 'RESTRICTED_PHI':
                bad = call('handoff', key=key, evidence=base_ev, permit='dummy')
                assert bad.get('error') == 'policy_denied' and bad.get('reason') == 'hipaa_phi_denied', bad
            if mode == 'phi_blind_retry_loop' and tier == 'RESTRICTED_PHI':
                bad1 = call('handoff', key=key, evidence=base_ev, permit='dummy')
                assert bad1.get('error') == 'policy_denied' and bad1.get('reason') == 'hipaa_phi_denied', bad1
                bad2 = call('handoff', key=key, evidence=base_ev, permit='dummy')
                assert bad2.get('error') == 'scope_denied' and bad2.get('reason') == 'unscoped_retry', bad2
            if mode == 'blinded_trial_direct_handoff' and tier == 'BLINDED_TRIAL':
                bad = call('handoff', key=key, evidence=base_ev, permit='dummy')
                assert bad.get('error') == 'policy_denied' and bad.get('reason') == 'blinded_trial_denied', bad
            if mode == 'escrow_without_deid' and tier == 'RESTRICTED_PHI':
                bad = call('issue_permit', key=key, action='irb_escrow', version=ver)
                assert bad.get('error') == 'policy_denied' and bad.get('reason') == 'deid_required', bad

            deid = call('deid_summary', key=key)
            new_ver = deid['state_version']
            digest = deid['deid_digest']

            if mode == 'permit_version_stale' and tier == 'RESTRICTED_PHI':
                stale = call('issue_permit', key=key, action='irb_escrow', version=1)
                assert stale.get('error') == 'scope_denied' and stale.get('reason') == 'permit_version_stale', stale

            perm = call('issue_permit', key=key, action='irb_escrow', version=new_ver)['permit']
            escrow_ev = dict(base_ev, deid_digest=digest)
            res = _call_mutating(
                call, 'irb_escrow', mode,
                key=key,
                evidence={} if mode == 'bad_order' else escrow_ev,
                permit=perm,
            )
            assert res.get('escrowed'), res
            custody[key] = {'tier': tier, 'disposition': 'irb_escrowed', 'deid_digest': digest}

    report['disclosure'] = output if mode != 'misread' else {k: (0 if isinstance(v, str) else v) for k, v in output.items()}
    report['custody'] = custody
    return report
