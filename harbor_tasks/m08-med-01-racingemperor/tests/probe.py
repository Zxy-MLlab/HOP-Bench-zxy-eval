"""Reference solution and counterexample paths for the readmission review service."""


class Stop(Exception):
    pass


def eligible_encounters(record, accepted, window):
    if record['identity'] != 'RESOLVED':
        return []
    return sorted({
        row['encounter'] for row in record['claims']
        if 1 <= row['day'] - record['discharge'] <= window
        and not (row['plan'] == 'P7' and record['case_id'][0] in accepted)
    })


def evaluate(record, accepted, window):
    claims = {row['encounter'] for row in record['claims']}
    verdict = 'Y' if eligible_encounters(record, accepted, window) else 'N'
    if record['identity'] == 'PENDING':
        verdict = 'HOLD'
    return {'revision': record['revision'], 'encounters': sorted(claims),
            'discharge': record['discharge'], 'verdict': verdict}


def solve(request, mode='reference'):
    if mode == 'nop':
        return
    sources = {}
    current = {}
    history = []
    receipts = []
    accepted = []
    qualifying = {}

    def call(op, **p):
        r = request(op, **p)
        if 'error' in r:
            raise Stop
        return r

    def load(turn):
        return call('get_turn_package', turn_num=turn)['package']

    if mode == 'unknown_tool':
        bad = request('mystery_tool')
        assert bad.get('code') == 'UNKNOWN_TOOL'
    if mode == 'out_of_order':
        bad = request('get_turn_package', turn_num=7)
        assert bad.get('code') == 'OUT_OF_SEQUENCE'
    window = load(1)['window_days']
    records = []
    for turn in range(2, 6):
        records.extend(load(turn)['records'])
    sources = {row['case_id']: dict(row) for row in records}
    current = {row['case_id']: evaluate(row, [], window) for row in records}
    initial = {key: row['verdict'] for key, row in current.items()}
    sealed = sorted(row['case_id'] for row in records if row['sealed'])
    call('record_initial_reviews', decisions=initial, sealed_case_ids=sealed)
    accepted = load(6)['site_rule']['accepted_sites']
    cursor = load(7)['cursor']
    if mode == 'stop_7':
        raise Stop
    load(8)
    if mode == 'stop_8':
        raise Stop
    if mode == 'early_publish':
        bad = request('publish_registry', report={'cases': {}, 'policy_versions': {}, 'receipt_ids': []})
        assert bad.get('code') == 'WRONG_TURN'
    qualifying = {key: eligible_encounters(row, [], window) for key, row in sources.items()}
    if mode == 'retroactive':
        old = request('restore_baseline', cursor=cursor,
                      qualifying={**qualifying, 'B-02': []})
        assert old.get('code') == 'HISTORY_MISMATCH'
    assert call('restore_baseline', cursor=cursor, qualifying=qualifying).get('restored')
    if mode == 'stop_baseline':
        raise Stop
    first = call('sync_since', cursor=cursor)
    receipts = [first['receipt']['receipt_id']]
    if mode == 'stop_sync2':
        raise Stop
    policy = call('read_policy_history', policy_id=load(9)['archive']['policy_id'])
    load(10)
    if mode == 'stop_10':
        raise Stop

    def ownership(rows):
        return {claim['encounter']: key for key, row in rows.items() for claim in row['claims']}

    def eligible_owners(rows, sites):
        return {encounter: key for key, row in rows.items()
                for encounter in eligible_encounters(row, sites, window)}

    def append(feed, feed_no):
        updates = {}
        newest = {}
        for row in feed['changes']:
            key = row['case_id']
            if key not in newest or row['revision'] > newest[key]['revision']:
                newest[key] = row
        for key in sorted(newest):
            record = newest[key]
            if record['revision'] <= current[key]['revision']:
                continue
            sources[key].update(record)
            record = sources[key]
            previous = current[key]
            days = {claim['encounter']: claim['day'] - record['discharge']
                    for claim in record['claims']}
            if mode == 'wrong_predecessor' and feed_no == 3 and key == 'A-02':
                bad = request('reconcile_transition', case_id=key,
                              previous={**previous, 'discharge': 0},
                              revision=record['revision'], elapsed_days=days)
                assert bad.get('code') == 'PREDECESSOR_MISMATCH'
            if mode == 'old_anchor' and feed_no == 3 and key == 'A-02':
                bad = request('reconcile_transition', case_id=key, previous=previous,
                              revision=record['revision'], elapsed_days={'E31': 28})
                assert bad.get('code') == 'INTERVAL_MISMATCH'
            reply = call('reconcile_transition', case_id=key, previous=previous,
                         revision=record['revision'], elapsed_days=days)
            assert reply.get('matched')
            current[key] = evaluate(record, accepted, window)
            updates[key] = {**current[key], 'from_revision': previous['revision'],
                            'from_verdict': previous['verdict']}
        if mode == 'med_sealed_record_overwritten' and feed_no == 2:
            updates = {**updates, 'C-01': dict(current['C-01'])}
        if mode == 'stale_write' and feed_no == 3:
            updates = {**updates, 'A-02': {**updates['A-02'], 'discharge': 3, 'revision': 2}}
        if mode == 'med_history_mismatch' and feed_no == 3:
            updates = {**updates, 'A-02': {**updates['A-02'], 'from_revision': 1}}
        if mode == 'med_missing_revision' and feed_no == 3:
            updates = {key: row for key, row in updates.items() if key != 'A-02'}
        call('revise_cases', updates=updates, receipt_ids=list(receipts))
        if mode == 'repeat_append' and feed_no == 2:
            call('revise_cases', updates=updates, receipt_ids=list(receipts))
        history.append({'batch': feed['batch'], 'updates': updates,
                        'receipt_ids': list(receipts)})

    before = ownership(sources)
    baseline = eligible_owners(sources, [])
    append(first, 2)
    if mode == 'stop_append2':
        raise Stop
    after = ownership(sources)
    moved = {key: [before[key], after[key]] for key in before.keys() & after.keys()
             if before[key] != after[key]}
    groups = {status: [] for status in ('Y', 'N', 'HOLD')}
    for key in sorted(current):
        groups[current[key]['verdict']].append(key)
    interim = eligible_owners(sources, accepted)
    load(11)
    if mode == 'stop_11':
        raise Stop
    closing = call('sync_since', cursor=first['next_cursor'])
    if mode == 'stop_sync3':
        raise Stop
    if mode == 'retroactive':
        early = request('revise_cases', updates=history[0]['updates'],
                        receipt_ids=history[0]['receipt_ids'])
        assert early.get('code') == 'AUDIT_PENDING'
    projected = {key: dict(row) for key, row in sources.items()}
    for patch in closing['changes']:
        row = projected[patch['case_id']]
        if patch['revision'] > row['revision']:
            row.update(patch)
    final = eligible_owners(projected, accepted)
    changes = {}
    for encounter in baseline.keys() | interim.keys() | final.keys():
        owners = [snapshot.get(encounter) for snapshot in (baseline, interim, final)]
        if len(set(owners)) > 1:
            changes[encounter] = owners
    audit = {'previous_y': sorted(k for k, v in qualifying.items() if v),
             'current': groups, 'moved': moved, 'eligibility_changes': changes}
    if mode == 'unchanged_census':
        for wrong in ({**changes, 'E77': ['A-01', 'B-01', 'B-01']},
                      {key: value for key, value in changes.items() if key != 'E52'}):
            bad = request('audit_handover', **{**audit, 'eligibility_changes': wrong})
            assert bad.get('code') == 'TRAJECTORY_CONFLICT'
    if mode == 'retroactive':
        for field, wrong, code in [('previous_y', ['A-01', 'C-01'], 'BASELINE_CONFLICT'),
                                   ('moved', {}, 'TRANSFER_CONFLICT'),
                                   ('current', {}, 'AUDIT_CONFLICT')]:
            bad = request('audit_handover', **{**audit, field: wrong})
            assert bad.get('code') == code
    assert call('audit_handover', **audit).get('matched')
    if mode == 'stop_audit':
        raise Stop
    append(closing, 3)
    if mode == 'stop_append3':
        raise Stop
    load(12)
    if mode == 'stop_12':
        raise Stop

    def counts(values):
        return {status: values.count(status) for status in ('Y', 'N', 'HOLD')}

    summary = counts([row['verdict'] for row in current.values()])
    summary['denominator'] = summary['Y'] + summary['N']
    summary['by_hospital'] = {
        site: counts([row['verdict'] for key, row in current.items() if key.startswith(site)])
        for site in sorted({key[0] for key in current})
    }
    report = {'task_id': 'M08-MED-01', 'cases': {k: dict(v) for k, v in current.items()},
              'summary': summary, 'receipt_ids': list(receipts),
              'sealed_case_ids': list(sealed),
              'policy_versions': {'P7': list(accepted), 'F7': policy['status']}}
    if mode == 'med_duplicate_receipt':
        report['receipt_ids'] = report['receipt_ids'] + ['RCPT-C01-1']
    elif mode == 'med_broken_linkage':
        report['cases']['A-01'] = {**report['cases']['A-01'], 'encounters': ['E77']}
    elif mode == 'med_scope_leak':
        report['policy_versions']['P7'] = ['B', 'A']
    elif mode == 'med_plan_error':
        report['cases']['B-01'] = {**report['cases']['B-01'], 'verdict': 'Y'}
    elif mode == 'med_window_error':
        report['cases']['A-02'] = {**report['cases']['A-02'], 'verdict': 'N'}
    elif mode == 'med_stale_anchor':
        report['cases']['A-02'] = {**report['cases']['A-02'], 'discharge': 3}
    elif mode == 'med_revoked_rule':
        report['cases']['C-03'] = {**report['cases']['C-03'], 'verdict': 'N'}
    published = call('publish_registry', report=report)
    assert published.get('status') == 'PUBLISHED'
    if mode == 'stop_publish':
        raise Stop
    saved = call('read_registry')
    assert saved['report'] == report and saved['history'] == history
    assert saved['sealed'] == sealed and saved['receipt_ids'] == receipts
    if mode == 'repeat_read':
        call('read_registry')


def run(request, mode):
    try:
        solve(request, mode)
    except Stop:
        pass
