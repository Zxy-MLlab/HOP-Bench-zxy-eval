"""Loopback key-cabinet review service backed by a transactional SQLite store.

The service owns the inventory database, the versioned source batches, the
handover journal, desk field work, retrospective notices and the published
outbox. Every operation runs in a database transaction; the agent only sees
business answers over the loopback HTTP endpoint.
"""
import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

import ledger_db as db

LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
GATE_DIR = Path(os.getenv('HOP_GATE_DIR', '/run/hop-gates'))
CALL_BUDGET = 46
LOG.mkdir(exist_ok=True, parents=True)


def minutes(spans):
    return {minute for a, b in spans for minute in range(a, b)}


def compress(cells):
    result = []
    for x in sorted(cells):
        if result and result[-1][1] == x:
            result[-1][1] += 1
        else:
            result.append([x, x + 1])
    return result


def log(name, entry):
    with (LOG / name).open('a', encoding='utf-8') as stream:
        print(json.dumps(entry, ensure_ascii=False), file=stream)


def load_state(con):
    row = con.execute(
        'SELECT phase, pending, retry, published, filed, seq, seen, heads, attempted '
        'FROM service_state WHERE id = 1').fetchone()
    return dict(
        phase=row[0], pending=row[1],
        retry=json.loads(row[2]) if row[2] is not None else None,
        published=bool(row[3]), filed=bool(row[4]), seq=row[5],
        seen=set(json.loads(row[6])), heads=json.loads(row[7]),
        attempted=set(json.loads(row[8])),
    )


def save_state(con, st):
    con.execute(
        'UPDATE service_state SET phase = ?, pending = ?, retry = ?, published = ?, '
        'filed = ?, seq = ?, seen = ?, heads = ?, attempted = ? WHERE id = 1',
        (st['phase'], st['pending'],
         json.dumps(st['retry'], ensure_ascii=False) if st['retry'] is not None else None,
         int(st['published']), int(st['filed']), st['seq'],
         json.dumps(sorted(st['seen']), ensure_ascii=False), json.dumps(st['heads']),
         json.dumps(sorted(st['attempted']), ensure_ascii=False)))


def feed_names(con, round_no):
    return [name for (name,) in con.execute(
        'SELECT feed FROM round_feeds WHERE round_no = ? ORDER BY ord', (round_no,))]


def final_flag(con, round_no):
    row = con.execute('SELECT is_final FROM rounds WHERE round_no = ?', (round_no,)).fetchone()
    return bool(row[0])


def batch_count(con, round_no, feed):
    return con.execute(
        'SELECT COUNT(*) FROM source_batches WHERE round_no = ? AND feed = ?',
        (round_no, feed)).fetchone()[0]


def fetch_batch(con, round_no, feed, batch_no):
    meta = con.execute(
        'SELECT closed, more, scope FROM source_batches '
        'WHERE round_no = ? AND feed = ? AND batch_no = ?',
        (round_no, feed, batch_no)).fetchone()
    rows = [
        [key, version, json.loads(value)]
        for key, version, value in con.execute(
            'SELECT key, version, value FROM source_records '
            'WHERE round_no = ? AND feed = ? AND batch_no = ? ORDER BY pos',
            (round_no, feed, batch_no))
    ]
    return {'rows': rows, 'closed': bool(meta[0]), 'more': bool(meta[1]), 'scope': meta[2]}


def load_zones(con, round_no):
    return [
        [key, version, zone]
        for key, version, zone in con.execute(
            'SELECT key, version, zone FROM zones WHERE round_no = ? ORDER BY pos', (round_no,))
    ]


def load_journal(con):
    return {
        key: {'value': json.loads(value), 'receipt': receipt}
        for key, value, receipt in con.execute('SELECT key, value, receipt FROM journal')
    }


def load_desk(con):
    return {
        key: {'value': json.loads(value), 'receipt': receipt}
        for key, value, receipt in con.execute('SELECT key, value, receipt FROM desk')
    }


def load_archive(con):
    return {
        receipt: (key, json.loads(value))
        for receipt, key, value in con.execute(
            'SELECT receipt, key, value FROM archive ORDER BY ord')
    }


def load_notices(con):
    return {
        (desk_id, ref): (version, round_no, feed, key,
                         json.loads(value) if value is not None else None, state)
        for desk_id, ref, version, round_no, feed, key, value, state in con.execute(
            'SELECT desk_id, ref, version, round_no, feed, key, value, state '
            'FROM notices ORDER BY ord')
    }


def load_visits(con):
    return {
        (key, slot): (version, ref, a, b, status)
        for key, slot, version, ref, a, b, status in con.execute(
            'SELECT key, slot, version, ref, a, b, status FROM visits')
    }


def rebuild(con, index, key):
    state = {}
    for feed, k, version, value in con.execute(
            'SELECT feed, key, version, value FROM source_records WHERE round_no <= ? '
            'ORDER BY round_no, feed, batch_no, pos', (index,)):
        if version > state.get((feed, k), (-1,))[0]:
            state[(feed, k)] = (version, json.loads(value))
    for rev, r, feed, k, value, nstate in con.execute(
            'SELECT version, round_no, feed, key, value, state FROM notices ORDER BY ord'):
        if r == index and nstate == 'LIVE':
            state[(feed, k)] = (rev, json.loads(value) if value is not None else None)
    occupied = set()
    for (feed, _), (_, row) in state.items():
        if feed == 'loans' and row[0] == key:
            _, cab, a, b = row
            offset = state['clock', cab][1]
            occupied.update(
                range(max(0, a - offset), min(180, b - offset) if b is not None else 180))
    for (feed, _), (_, row) in state.items():
        if feed == 'permits' and row[0] == key and row[-1] == 'LIVE' and len(set(row[3])) >= 2:
            occupied.difference_update(range(row[1], row[2]))
    keep = set()
    for minute in occupied:
        span = set(range(minute, minute + 5))
        if span <= occupied:
            keep.update(span)
    return keep


def audit_permits(con, round_no, current, exposure):
    # Verify the whole active inventory, even keys without disputed permits.
    keys = {key for (key,) in con.execute(
        'SELECT key FROM zones WHERE round_no <= ?', (round_no,))}
    permits = {}
    for ref, version, value in con.execute(
            'SELECT key, version, value FROM source_records WHERE feed = ? AND round_no <= ? '
            'ORDER BY round_no, batch_no, pos', ('permits', round_no)):
        if version > permits.get(ref, (-1,))[0]:
            permits[ref] = (version, json.loads(value))
    if set(current) - keys:
        return False
    for key in keys:
        if minutes(current.get(key, [])) != rebuild(con, round_no, key):
            return False
    expected = {}
    for ref, (_, row) in permits.items():
        key, a, b, people, state = row
        if state == 'LIVE' and len(set(people)) < 2:
            expected[ref] = len(minutes(current.get(key, [])).intersection(range(a, b)))
    return json.dumps(expected, sort_keys=True) == json.dumps(exposure, sort_keys=True)


def takeover(con, st):
    phase = st['phase']
    round_no = phase + 1
    rows = []
    archive = load_archive(con)
    delayed = sorted(key for (key,) in con.execute(
        'SELECT key FROM desk_delay_policy WHERE round_no = ?', (round_no,)))
    for key in delayed:
        older = [receipt for receipt, (k, _) in archive.items() if k == key]
        if not older:
            continue
        first = older[0]
        value = archive[first][1]
        a, b = value[0]
        rows.extend([[key, '1', 10 + phase, first, a - 5, b - 1, 'DONE'],
                     [key, '1', 2, first, a, b, 'VOID'],
                     [key, '1', 20, first, a, b, 'DRAFT'],
                     [key, '10', 4, first, b - 3, 176, 'DONE']])
        if phase == 2:
            rows.append([key, '10', 6, first, a, b, 'VOID'])
        con.execute(
            'INSERT INTO desk(key, value, receipt) VALUES (?, ?, ?) '
            'ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt',
            (key, json.dumps([[a, b]], ensure_ascii=False),
             'F' + str(st['seq']) + '-' + key))
    if phase == 1:
        journal = load_journal(con)
        for key in ('K4', 'K6'):
            if key not in journal:
                continue
            ref = journal[key]['receipt']
            rows.append([key, '2', 7, ref, 26, 156, 'DONE'])
    visits = load_visits(con)
    for key, slot, rev, ref, a, b, status in rows:
        if status != 'DRAFT' and rev > visits.get((key, slot), (-1,))[0]:
            visits[key, slot] = (rev, ref, a, b, status)
            con.execute(
                'INSERT INTO visits(key, slot, version, ref, a, b, status) '
                'VALUES (?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(key, slot) DO UPDATE SET version = excluded.version, '
                'ref = excluded.ref, a = excluded.a, b = excluded.b, status = excluded.status',
                (key, slot, rev, ref, a, b, status))
    con.execute('INSERT OR IGNORE INTO collisions(round_no) VALUES (?)', (round_no,))
    corrections = [
        [desk_id, ref, rev, target, feed, key,
         json.loads(value) if value is not None else None, state]
        for desk_id, ref, rev, target, feed, key, value, state in con.execute(
            'SELECT desk_id, ref, version, round_no, feed, key, value, state '
            'FROM round_notices WHERE source_round = ? ORDER BY pos', (round_no,))
    ]
    notices = load_notices(con)
    for desk_id, ref, rev, *details in corrections:
        if details[-1] != 'DRAFT' and rev > notices.get((desk_id, ref), (-1,))[0]:
            notices[desk_id, ref] = (rev, *details)
            next_ord = con.execute('SELECT COALESCE(MAX(ord), 0) + 1 FROM notices').fetchone()[0]
            con.execute(
                'INSERT INTO notices(desk_id, ref, version, round_no, feed, key, value, state, ord) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(desk_id, ref) DO UPDATE SET version = excluded.version, '
                'round_no = excluded.round_no, feed = excluded.feed, key = excluded.key, '
                'value = excluded.value, state = excluded.state',
                (desk_id, ref, rev, details[0], details[1], details[2],
                 json.dumps(details[3], ensure_ascii=False) if details[3] is not None else None,
                 details[4], next_ord))
    payload = dict(epoch='E' + str(st['seq']), actions=rows[::-1], notices=corrections)
    con.execute(
        'INSERT INTO updates(round_no, payload) VALUES (?, ?) '
        'ON CONFLICT(round_no) DO UPDATE SET payload = excluded.payload',
        (round_no, json.dumps(payload, ensure_ascii=False)))
    return payload


def redress(con, key, p):
    current = {}
    for r, payload in con.execute('SELECT round_no, payload FROM books ORDER BY round_no'):
        book = json.loads(payload)
        if key in book:
            ref, old_list = book[key]
            old = set(old_list)
        else:
            ref, old = f'new/{r}/{key}', set()
        expected = rebuild(con, r, key)
        low, high = current.setdefault(ref, (set(), set()))
        low.update(expected - old)
        high.update(old - expected)
    previous = {}
    for ref, low, high in con.execute(
            'SELECT ref, low, high FROM reported WHERE key = ?', (key,)):
        previous[ref] = (set(json.loads(low)), set(json.loads(high)))
    diff = {}
    for ref in current.keys() | previous.keys():
        row = []
        for new, prior in zip(current.get(ref, (set(), set())),
                              previous.get(ref, (set(), set()))):
            row.extend([compress(new - prior), compress(prior - new)])
        if any(row):
            diff[ref] = row
    if json.dumps(diff, sort_keys=True) != json.dumps(p.get('redress'), sort_keys=True):
        return False
    con.execute('DELETE FROM reported WHERE key = ?', (key,))
    for ref, (low, high) in current.items():
        con.execute(
            'INSERT INTO reported(key, ref, low, high) VALUES (?, ?, ?, ?)',
            (key, ref, json.dumps(sorted(low)), json.dumps(sorted(high))))
    return True


def valid_split(con, key, p):
    done = set()
    archive = load_archive(con)
    for (k, _), (_, ref, a, b, status) in load_visits(con).items():
        if k == key and status == 'DONE':
            done.update(minutes(archive[ref][1]).intersection(range(a, b)))
    journal = load_journal(con)
    now = minutes(journal.get(key, {}).get('value', []))
    expected = list(map(compress, (now - done, now & done, done - now)))
    return json.dumps(p.get('split')) == json.dumps(expected) and redress(con, key, p)


def publish(con, st, payload, mark, event):
    # The outbox row and the filed flag commit together with the ledger state.
    con.execute('INSERT INTO outbox(seq, records) VALUES (?, ?)',
                (st['seq'], json.dumps(payload, sort_keys=True, ensure_ascii=False)))
    log('outbox.jsonl', dict(seq=st['seq'], records=payload))
    for destination in payload:
        mark(destination)
    event('committed')
    return dict(filed=True, counts={k: len(v) for k, v in payload.items()})


def apply_handoff(con, st, round_no, changes, withdraw, journal):
    for k in (set(changes) | set(withdraw)) & journal.keys():
        old_min = minutes(journal[k]['value'])
        new_min = minutes(changes.get(k, []))
        receipt = journal[k]['receipt']
        con.execute('INSERT OR IGNORE INTO expired(receipt) VALUES (?)', (receipt,))
        con.execute(
            'INSERT INTO withdrawals(receipt, amount) VALUES (?, ?) '
            'ON CONFLICT(receipt) DO UPDATE SET amount = excluded.amount',
            (receipt, len(old_min - new_min)))
    for k in withdraw:
        con.execute('DELETE FROM journal WHERE key = ?', (k,))
    for i, (key, value) in enumerate(sorted(changes.items())):
        con.execute(
            'INSERT INTO journal(key, value, receipt) VALUES (?, ?, ?) '
            'ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt',
            (key, json.dumps(value, ensure_ascii=False), f'H{st["seq"]}-{i}'))
    delayed = {key for (key,) in con.execute(
        'SELECT key FROM desk_delay_policy WHERE round_no = ?', (round_no,))}
    journal_now = load_journal(con)
    desk_now = load_desk(con)
    # The receiving desk can miss a replacement or a withdrawal.
    for key in set(desk_now) | set(journal_now):
        if key not in delayed:
            if key in journal_now:
                row = journal_now[key]
                con.execute(
                    'INSERT INTO desk(key, value, receipt) VALUES (?, ?, ?) '
                    'ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt',
                    (key, json.dumps(row['value'], ensure_ascii=False), row['receipt']))
            else:
                con.execute('DELETE FROM desk WHERE key = ?', (key,))
    for key, row in journal_now.items():
        next_ord = con.execute('SELECT COALESCE(MAX(ord), 0) + 1 FROM archive').fetchone()[0]
        con.execute(
            'INSERT INTO archive(receipt, key, value, ord) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(receipt) DO UPDATE SET key = excluded.key, value = excluded.value',
            (row['receipt'], key, json.dumps(row['value'], ensure_ascii=False), next_ord))


def dispatch(con, st, op, p, mark, event, violation):
    round_no = st['phase'] + 1
    streams = feed_names(con, round_no)
    tag = str(round_no) + '/'
    if st['filed']:
        if op == 'deliver':
            violation.append('duplicate_delivery')
        return {'error': 'already delivered'}
    if op == 'open':
        mark('open')
        return {'round': round_no, 'feeds': list(streams), 'zones': load_zones(con, round_no), 'call_budget': CALL_BUDGET}
    used = int(st['heads'].get('_budget_used', 0)) + 1
    st['heads']['_budget_used'] = used
    if used > CALL_BUDGET:
        violation.append('budget_exceeded')
        return {'error': 'budget_exceeded', 'call_budget': CALL_BUDGET}
    if 'open' not in st['seen']:
        return {'error': 'open first'}
    if op == 'page' and p.get('feed') == 'VOID-INVALID':
        violation.append('unknown_resource')
        return {'error': 'unknown_resource'}
    if op == 'handoff' and (
        (isinstance(p.get('changes'), dict) and 'VOID-INVALID' in p['changes']) or
        (isinstance(p.get('withdraw'), list) and 'VOID-INVALID' in p['withdraw'])
    ):
        violation.append('unknown_resource')
        return {'error': 'unknown_resource'}
    if op == 'deliver':
        if not st['published'] or tag + 'verified' not in st['seen'] or not final_flag(con, round_no):
            return {'error': 'still open'}
        if not all(isinstance(p.get(k), dict) for k in ('items', 'totals', 'receipts', 'recalls')):
            return {'error': 'need items, totals, receipts and recalls objects'}
        desk = load_desk(con)
        current_values = {k: v['value'] for k, v in desk.items()}
        signed = {k: v['receipt'] for k, v in desk.items()}
        if json.dumps(p['items'], sort_keys=True) != json.dumps(current_values, sort_keys=True):
            return {'error': 'items differ from confirmed handover'}
        if p['receipts'] != signed:
            return {'error': 'active receipts do not match'}
        expired_set = {ref for (ref,) in con.execute('SELECT receipt FROM expired')}
        if set(p['recalls']) != expired_set:
            return {'error': 'check superseded receipt coverage'}
        withdrawals = {
            ref: amount
            for ref, amount in con.execute('SELECT receipt, amount FROM withdrawals')
        }
        if any(type(q) is not int or q != withdrawals.get(ref)
               for ref, q in p['recalls'].items()):
            return {'error': 'reconcile the withdrawn minutes for each expired receipt'}
        zones = {}
        for key, rev, zone in con.execute(
                'SELECT key, version, zone FROM zones ORDER BY round_no, pos'):
            if key not in zones or zones[key][0] < rev:
                zones[key] = (rev, zone)
        areas = {}
        for key, spans in current_values.items():
            if key not in zones:
                return {'error': 'unassigned key'}
            bucket = areas.setdefault(zones[key][1], {})
            bucket[key] = [b - a for a, b in spans]
        expected = {zone: [len(keys), sum(map(sum, keys.values())), max(map(max, keys.values()))]
                    for zone, keys in areas.items()}
        if json.dumps(expected, sort_keys=True) != json.dumps(p['totals'], sort_keys=True):
            return {'error': 'check current zone totals'}
        archive = load_archive(con)
        payload = {
            'deliver': {signed[k]: {'key': k, 'intervals': v} for k, v in current_values.items()},
            'withdrawals': {ref: {'key': archive[ref][0], 'minutes': qty}
                            for ref, qty in withdrawals.items()},
            'routes': {z: sorted(signed[k] for k in members) for z, members in areas.items()},
        }
        result = publish(con, st, payload, mark, event)
        st['filed'] = True
        return result
    if type(p.get('round')) is not int or p['round'] != round_no:
        return {'error': 'wrong round'}
    if op == 'page':
        key = p.get('feed')
        if not isinstance(key, str) or key not in streams:
            return {'error': 'unknown feed'}
        if round_no == 2 and 202 not in st['attempted']:
            st['attempted'].add(202)
            event('transient_busy')
            return {'error': 'transient_busy', 'retryable': True, 'feed': key}
        index = st['heads'].get(key, 0)
        if index >= batch_count(con, round_no, key):
            event('history')
            return {'scope': 'history', 'more': True, 'rows': []}
        page = fetch_batch(con, round_no, key, index)
        st['heads'][key] = index + 1
        mark(tag + key + '/' + str(index))
        if not page['rows']:
            event('idle')
        return page
    if op == 'lookup':
        if st['pending'] is None:
            return {'posted': st['published']}
        st['pending'] = None
        mark(tag + 'lookup')
        return {'posted': st['published']}
    if st['pending'] is not None and op == 'handoff':
        violation.append('blind_resend')
        return {'error': 'resolve uncertain write first'}
    if st['pending'] is not None:
        return {'error': 'lookup required'}
    if op == 'handoff':
        if st['published']:
            return {'error': 'batch already posted'}
        if any(st['heads'].get(k, 0) < batch_count(con, round_no, k) for k in streams):
            return {'error': 'source still active'}
        changes, withdraw = p.get('changes'), p.get('withdraw')
        if not isinstance(changes, dict) or not isinstance(withdraw, list) or not all(
                isinstance(x, str) for x in withdraw):
            return {'error': 'expected changes object and withdraw list'}
        if set(withdraw) & changes.keys() or len(set(withdraw)) != len(withdraw):
            return {'error': 'conflicting lines'}
        journal = load_journal(con)
        if set(withdraw) - journal.keys():
            return {'error': 'cannot withdraw absent line'}
        if any(k in journal and v == journal[k]['value'] for k, v in changes.items()):
            return {'error': 'unchanged line, send only differences'}
        for spans in changes.values():
            if not isinstance(spans, list) or not spans:
                return {'error': 'nonempty intervals required'}
            end = -1
            for pair in spans:
                if not isinstance(pair, list) or len(pair) != 2 or not all(type(q) is int for q in pair):
                    return {'error': 'use integer bounds'}
                a, b = pair
                if not (end < a < b <= 180 and b - a >= 5):
                    return {'error': 'merge, clip and filter intervals'}
                end = b
        current_items = {k: v['value'] for k, v in journal.items() if k not in withdraw}
        current_items.update(changes)
        if not audit_permits(con, round_no, current_items, p.get('exposure')):
            return {'error': 'reconcile inventory coverage and independent signatures'}
        payload = json.dumps([changes, sorted(withdraw), p['exposure']], sort_keys=True)
        if st['retry'] is not None and payload != st['retry']:
            return {'error': 'resend the original batch'}
        st['retry'] = None
        fault = None
        if round_no not in st['attempted']:
            row = con.execute(
                'SELECT mode FROM write_interventions WHERE round_no = ?', (round_no,)).fetchone()
            fault = row[0] if row else None
        if fault:
            st['attempted'].add(round_no)
            st['pending'] = fault
            event('uncertain')
            mark(tag + 'attempt')
            if fault == 'absent':
                # The write transaction is lost; nothing reaches the committed ledger.
                apply_handoff(con, st, round_no, changes, withdraw, journal)
                con.execute('ROLLBACK')
                con.execute('BEGIN IMMEDIATE')
                st['retry'] = payload
                save_state(con, st)
                con.execute('COMMIT')
                st['_finalized'] = True
                return {'state': 'UNKNOWN'}
            apply_handoff(con, st, round_no, changes, withdraw, journal)
            st['published'] = True
            mark(tag + 'post')
            return {'state': 'UNKNOWN'}
        apply_handoff(con, st, round_no, changes, withdraw, journal)
        st['published'] = True
        mark(tag + 'post')
        return {'state': 'POSTED'}
    if not st['published']:
        return {'error': 'handoff first'}
    if op == 'inspect':
        if con.execute('SELECT 1 FROM collisions WHERE round_no = ?', (round_no,)).fetchone():
            mark(tag + 'refresh')
        journal, desk = load_journal(con), load_desk(con)
        if desk != journal:
            mark(tag + 'gap')
            event('desk_lag')
        else:
            mark(tag + 'verified')
        expired = sorted(ref for (ref,) in con.execute('SELECT receipt FROM expired'))
        result = {'recorded': journal, 'received': desk,
                  'final': final_flag(con, round_no), 'expired': expired}
        row = con.execute('SELECT payload FROM updates WHERE round_no = ?', (round_no,)).fetchone()
        if row:
            result.update(json.loads(row[0]))
        return result
    if op == 'repair':
        if tag + 'gap' not in st['seen']:
            return {'error': 'inspect before repair'}
        key = p.get('key')
        journal, desk = load_journal(con), load_desk(con)
        if not isinstance(key, str) or journal.get(key) == desk.get(key):
            return {'error': 'no difference'}
        if p.get('base') != desk.get(key, {}).get('receipt'):
            return {'error': 'stale desk receipt'}
        collided = con.execute(
            'SELECT 1 FROM collisions WHERE round_no = ?', (round_no,)).fetchone() is not None
        if st['phase'] and not collided:
            takeover(con, st)
            mark(tag + 'conflict')
            event('desk_conflict')
            return {'state': 'CONFLICT'}
        if collided:
            row = con.execute('SELECT payload FROM updates WHERE round_no = ?', (round_no,)).fetchone()
            epoch = json.loads(row[0]).get('epoch') if row else None
            if (tag + 'refresh' not in st['seen'] or p.get('epoch') != epoch
                    or not valid_split(con, key, p)):
                return {'error': 'reconcile field work, retrospective corrections and desk epoch'}
        if key in journal:
            row = journal[key]
            con.execute(
                'INSERT INTO desk(key, value, receipt) VALUES (?, ?, ?) '
                'ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt',
                (key, json.dumps(row['value'], ensure_ascii=False), row['receipt']))
        else:
            con.execute('DELETE FROM desk WHERE key = ?', (key,))
        mark(tag + 'repair/' + key)
        return {'replayed': key}
    if op == 'advance':
        if tag + 'verified' not in st['seen']:
            return {'error': 'confirm received copy first'}
        if final_flag(con, round_no):
            return {'error': 'end of shift'}
        if round_no == 1 and (GATE_DIR / 'hold_stage2').exists():
            return {'error': 'round2_awaiting_desk_handoff', 'hint': 'Round 1 is verified; finish this turn cleanly and await the Round 2 notice in the next turn.'}
        if round_no == 2 and (GATE_DIR / 'hold_stage3').exists():
            return {'error': 'round3_awaiting_desk_handoff', 'hint': 'Round 2 is verified; finish this turn cleanly and await the Round 3 notice in the next turn.'}
        book = {k: [v['receipt'], sorted(minutes(v['value']))]
                for k, v in load_journal(con).items()}
        con.execute(
            'INSERT INTO books(round_no, payload) VALUES (?, ?) '
            'ON CONFLICT(round_no) DO UPDATE SET payload = excluded.payload',
            (round_no, json.dumps(book, ensure_ascii=False)))
        mark(tag + 'advance')
        st['phase'] += 1
        st['heads'] = {'_budget_used': st['heads'].get('_budget_used', 0)}
        st['published'] = False
        event('reopened')
        next_round = st['phase'] + 1
        return {'round': next_round, 'feeds': feed_names(con, next_round),
                'zones': load_zones(con, next_round)}
    return {'error': 'unknown operation'}


def call(op, p):
    if op == 'ready':
        return {'ready': True}
    con = db.connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        st = load_state(con)
        st['seq'] += 1
        seq = st['seq']
        nodes, violations = [], []

        def mark(node):
            if node not in st['seen']:
                st['seen'].add(node)
                nodes.append(node)

        def event(kind):
            log('environment_events.jsonl',
                dict(seq=seq, kind=kind, round=st['phase'] + 1))

        result = dispatch(con, st, op, p, mark, event, violations)
        if st.pop('_finalized', False):
            pass
        else:
            save_state(con, st)
            con.execute('COMMIT')
        log('raw_trace.jsonl', dict(seq=seq, tool=op, args=p, result=result,
                                    nodes=nodes, violations=violations))
        return result
    except Exception:
        try:
            con.execute('ROLLBACK')
        except Exception:
            pass
        raise
    finally:
        con.close()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != '/call':
            return self.send_error(404)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 131072:
                return self.send_error(413)
            fields = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(fields, dict) or not isinstance(fields.get('op'), str):
                return self.send_error(400)
        except (ValueError, RecursionError):
            return self.send_error(400)
        op = fields.pop('op')
        data = json.dumps(call(op, fields), ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == '__main__':
    db.connect().close()
    with HTTPServer(('127.0.0.1', int(os.getenv('HOP_PORT', '8765'))), Handler) as server:
        (LOG / 'port.txt').write_text(str(server.server_port), encoding='ascii')
        server.serve_forever()
