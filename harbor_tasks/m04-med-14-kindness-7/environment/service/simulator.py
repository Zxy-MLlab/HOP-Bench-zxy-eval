"""Loopback imaging downtime schedule service backed by a transactional SQLite store.

The service owns the register volumes, addenda, correction letters, locked
snapshots, certifications and the final filing. Every operation runs in a
database transaction; the agent only sees business answers over the loopback
HTTP endpoint.
"""
import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

import schedule_db as db

LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
LOG.mkdir(exist_ok=True, parents=True)


def log(name, entry):
    with (LOG / name).open('a', encoding='utf-8') as stream:
        print(json.dumps(entry), file=stream)


def load_state(con):
    row = con.execute(
        'SELECT phase, seq, seen, old_items, old_groups FROM service_state WHERE id = 1').fetchone()
    return dict(phase=row[0], seq=row[1], seen=set(json.loads(row[2])),
                old_items=json.loads(row[3]), old_groups=json.loads(row[4]))


def save_state(con, st):
    con.execute(
        'UPDATE service_state SET phase = ?, seq = ?, seen = ?, old_items = ?, old_groups = ? '
        'WHERE id = 1',
        (st['phase'], st['seq'], json.dumps(sorted(st['seen'])),
         json.dumps(st['old_items'], sort_keys=True),
         json.dumps(st['old_groups'], sort_keys=True)))


def policy(con):
    return con.execute("SELECT v FROM policy WHERE k = 'early'").fetchone()[0]


def owners(con):
    return [owner for (owner,) in con.execute('SELECT owner FROM owners ORDER BY ord')]


def groups(con):
    out = {}
    for name, owner in con.execute(
            'SELECT g.name, m.owner FROM groups g JOIN group_members m ON m.grp = g.name '
            'ORDER BY g.ord, m.pos'):
        out.setdefault(name, []).append(owner)
    return out


def volume_names(con):
    return [name for (name,) in con.execute('SELECT name FROM volumes ORDER BY ord')]


def letter_names(con):
    return [name for (name,) in con.execute('SELECT name FROM letter_groups ORDER BY ord')]


def _row(owner, row_id, rev, state, day, start, duration, unit, reason):
    return dict(owner=owner, id=row_id, rev=rev, state=state, day=day,
                start=start, duration=duration, unit=unit, reason=reason)


def volume_rows(con, volume):
    return [_row(*row) for row in con.execute(
        'SELECT owner, row_id, rev, state, day, start, duration, unit, reason '
        'FROM volume_rows WHERE volume = ? ORDER BY pos', (volume,))]


def letter_rows(con, grp):
    return [_row(*row) for row in con.execute(
        'SELECT owner, row_id, rev, state, day, start, duration, unit, reason '
        'FROM letter_rows WHERE grp = ? ORDER BY pos', (grp,))]


def addenda(con, volume):
    return [[owner, rev, state, start, end] for owner, rev, state, start, end in con.execute(
        'SELECT owner, rev, state, start_day, end_day FROM addenda '
        'WHERE volume = ? ORDER BY pos', (volume,))]


def patch(con):
    values = dict(con.execute('SELECT k, v FROM patch'))
    return dict(owners=json.loads(values['owners']), days=json.loads(values['days']),
                rule=json.loads(values['rule']))


def load_stamps(con):
    order = {name: i for i, name in enumerate(volume_names(con))}
    rows = [(volume, stamp) for volume, stamp in con.execute('SELECT volume, stamp FROM stamps')]
    rows.sort(key=lambda item: order[item[0]])
    return dict(rows)


def load_book(con):
    return {key: [volume, rev, state] for key, volume, rev, state in con.execute(
        'SELECT key, volume, rev, state FROM book')}


def load_receipts(con):
    return {grp: dict(receipt=receipt, items=json.loads(items), summary=json.loads(summary))
            for grp, receipt, items, summary in con.execute(
                'SELECT grp, receipt, items, summary FROM certifications ORDER BY grp')}


def measure(rows):
    intervals = []
    for row, patched in rows:
        if row['reason'] == 'TEST':
            continue
        if row['reason'] == 'MOVE' and not patched:
            continue
        start = row['start']
        factor = 15 if row['unit'] == 'BLOCK' else 1
        intervals.append((start, start + row['duration'] * factor))
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    lengths = [b - a for a, b in merged]
    total, longest = sum(lengths), max(lengths, default=0)
    return [total, longest, int(total >= 1900 or longest >= 150)]


def aggregate(items):
    need = [k for k, v in items.items() if v[2]]
    roster = list(items) if len(need) >= 2 else need
    return [sum(v[0] for v in items.values()), len(need), sorted(roster)]


def report(records, owner_groups, patch_data):
    index = {k: [] for members in owner_groups.values() for k in members}
    for v, row in records.values():
        if row['state'] != 'POSTED':
            continue
        matches = False
        if patch_data:
            lo, hi = patch_data['days']
            matches = (row['owner'] in patch_data['owners'] and lo <= row['day'] <= hi)
            if row['day'] in patch_data['protected'].get(row['owner'], ()):
                matches = False
        index[row['owner']].append((row, matches))
    items = {k: measure(rows) for k, rows in index.items()}
    group_rows = {g: aggregate({k: items[k] for k in members})
                  for g, members in owner_groups.items()}
    return items, group_rows


def audits(records, owner_groups, items, group_rows, prior):
    return {
        'downtime_merge': {k: v[:2] for k, v in items.items()},
        'dispatch_verify': {g: v[2] for g, v in group_rows.items()},
    }


def consistent(items, summary):
    return json.dumps(summary) == json.dumps(aggregate(items))


def corrected_ledger(con, st):
    book = load_book(con)
    owner_groups = groups(con)
    records = {}
    for volume in volume_names(con):
        for row in volume_rows(con, volume):
            key = row['owner'] + '/' + row['id']
            if book.get(key) == [volume, row['rev'], row['state']]:
                records[key] = (volume, row)
    for grp in letter_names(con):
        for row in letter_rows(con, grp):
            key = row['owner'] + '/' + row['id']
            if key in book and book[key][1] == row['rev']:
                records[key] = (book[key][0], row)
    protected = {}
    for owner in owners(con):
        terms = [(rev, start, end) for rev, start, end in con.execute(
            "SELECT rev, start_day, end_day FROM addenda WHERE owner = ? AND state = 'SIGNED'",
            (owner,))]
        if terms:
            _, start, end = max(terms)
            protected[owner] = range(start, end + 1)
    patch_data = dict(patch(con), protected=protected)
    items, group_rows = report(records, owner_groups, patch_data)
    return items, group_rows, audits(records, owner_groups, items, group_rows, st['old_groups'])


def valid_rows(rows):
    return all(isinstance(v, list) and len(v) == 3 and all(type(q) is int and q >= 0 for q in v)
               for v in rows.values())


def covered(con, p):
    items, group_rows = p.get('items'), p.get('groups')
    return (isinstance(items, dict) and set(items) == set(owners(con)) and valid_rows(items)
            and isinstance(group_rows, dict) and set(group_rows) == set(groups(con))
            and all(isinstance(v, list) and len(v) == 3 for v in group_rows.values()))


def dispatch(con, st, op, p, mark, event, violations):
    owner_list = owners(con)
    volume_list = volume_names(con)
    letter_list = letter_names(con)
    if ((op == 'read' and p.get('volume') not in volume_list) or
            (op == 'excerpt' and (p.get('volume') not in volume_list or
                                  p.get('owner') not in owner_list)) or
            (op in ('letter', 'certify') and p.get('group') not in letter_list)):
        violations.append('unknown_resource')
        return {'error': 'unknown_resource'}
    if 'finish' in st['seen']:
        if op == 'finish':
            violations.append('duplicate_finish')
        return {'error': 'closed'}
    if op == 'open':
        mark('open')
        return dict(policy=policy(con), groups=groups(con), volumes=volume_list[:4])
    if 'open' not in st['seen']:
        return {'error': 'open first'}
    if op == 'anchor':
        mark('anchor/' + str(st['phase']))
        stamps = load_stamps(con)
        return dict(policy=policy(con), groups=groups(con),
                    patch=patch(con) if st['phase'] else None,
                    addenda={v: addenda(con, v) for v in stamps})
    if op == 'read':
        v = p.get('volume')
        allowed = volume_list[:4 if not st['phase'] else 8]
        if not isinstance(v, str) or v not in allowed:
            return {'error': 'volume not released'}
        stamps = load_stamps(con)
        if v not in stamps:
            stamp = f'D{st["seq"]}-{v}'
            con.execute('INSERT INTO stamps(volume, stamp, seq) VALUES (?, ?, ?)',
                        (v, stamp, st['seq']))
            mark(v)
            for row in volume_rows(con, v):
                key = row['owner'] + '/' + row['id']
                if row['state'] != 'DRAFT':
                    con.execute(
                        'INSERT INTO book(key, volume, rev, state) VALUES (?, ?, ?, ?) '
                        'ON CONFLICT(key) DO UPDATE SET volume = excluded.volume, '
                        'rev = excluded.rev, state = excluded.state '
                        'WHERE excluded.rev > book.rev',
                        (key, v, row['rev'], row['state']))
            event('register')
        else:
            event('reread')
            stamp = stamps[v]
        return dict(rows=volume_rows(con, v), addenda=addenda(con, v), stamp=stamp)
    if op == 'excerpt':
        v = p.get('volume')
        owner = p.get('owner')
        stamps = load_stamps(con)
        if not isinstance(v, str) or v not in stamps or owner not in owner_list:
            return {'error': 'select a read volume and a full owner'}
        mark('excerpt/' + str(st['phase']) + '/' + v + '/' + owner)
        return dict(rows=[x for x in volume_rows(con, v) if x['owner'] == owner])
    if op == 'snapshot':
        stamps = load_stamps(con)
        if type(p.get('round')) is not int or p['round'] != st['phase'] + 1 or st['phase'] >= 2:
            return {'error': 'immutable snapshot'}
        if len(stamps) != (st['phase'] + 1) * 4 or stamps != p.get('stamps'):
            return {'error': 'collect and retain all issued volume stamps'}
        if not covered(con, p):
            return {'error': 'check report coverage'}
        owner_groups = groups(con)
        if not all(consistent({k: p['items'][k] for k in members}, p['groups'][g])
                   for g, members in owner_groups.items()):
            return {'error': 'group rollup disagrees with member rows'}
        round_no = st['phase'] + 1
        mark('snapshot' + str(round_no))
        con.execute(
            'INSERT INTO snapshots(round_no, items, groups, seq) VALUES (?, ?, ?, ?)',
            (round_no, json.dumps(p['items'], sort_keys=True),
             json.dumps(p['groups'], sort_keys=True), st['seq']))
        st['phase'] += 1
        if st['phase'] == 1:
            event('retroactive_patch')
            return dict(patch=patch(con), volumes=volume_list[4:])
        st['old_items'] = p['items']
        st['old_groups'] = p['groups']
        event('late_letters')
        return dict(letters=letter_list)
    if st['phase'] != 2:
        return {'error': 'complete both snapshots'}
    g = p.get('group')
    if op in ('letter', 'certify'):
        if not isinstance(g, str) or g not in letter_list:
            return {'error': 'check affected group'}
        rows = letter_rows(con, g)
        if op == 'letter':
            mark('letter/' + g)
            return dict(rows=rows)
        if 'letter/' + g not in st['seen']:
            return {'error': 'read the correction letter'}
        receipts = load_receipts(con)
        if g in receipts:
            return {'error': 'already certified'}
        evidence = p.get('proof')
        keys = {x['owner'] + '/' + x['id']: x['rev'] for x in rows}
        if not isinstance(evidence, dict) or keys.keys() != evidence.keys():
            return {'error': 'incomplete evidence'}
        book = load_book(con)
        for key, rev in keys.items():
            record = book[key]
            if (evidence[key] != record + ['APPLY' if record[1] == rev else 'SKIP']
                    or type(evidence[key][1]) is not int):
                return {'error': 'check source, signed version and disposition'}
        owner_groups = groups(con)
        if (not isinstance(p.get('items'), dict) or set(p['items']) != set(owner_groups[g])
                or not valid_rows(p['items'])):
            return {'error': 'provide all member rows'}
        if not isinstance(p.get('summary'), list) or len(p['summary']) != 3:
            return {'error': 'provide revised group decision'}
        if not consistent(p['items'], p['summary']):
            return {'error': 'group rollup disagrees with member rows'}
        patch_data = patch(con)
        required = {}
        for row in rows:
            owner = row['owner']
            key = owner + '/' + row['id']
            if book[key][1] != row['rev'] or owner not in patch_data['owners']:
                continue
            if not patch_data['days'][0] <= row['day'] <= patch_data['days'][1]:
                continue
            candidates = [(rev_no, volume, start, end) for volume, rev_no, start, end in con.execute(
                "SELECT volume, rev, start_day, end_day FROM addenda "
                "WHERE owner = ? AND state = 'SIGNED'", (owner,))]
            if candidates:
                revision, volume, start, end = max(candidates)
                if start <= row['day'] <= end:
                    required[key] = [volume, revision]
        if p.get('exceptions') != required:
            return {'error': 'recheck grandfathered dates and signed addendum sources'}
        expected, _, _ = corrected_ledger(con, st)
        if any(expected[k] != v for k, v in p['items'].items()):
            return {'error': 'recompute corrected member values'}
        changes = sorted(k for k in owner_groups[g] if st['old_items'][k] != p['items'][k])
        if (p.get('changed') != changes or
                p.get('status') != ('REPLACE' if st['old_groups'][g] != p['summary'] else 'KEEP')):
            return {'error': 'check change against snapshot 2'}
        mark('certify/' + g)
        receipt = f'C{st["seq"]}-{g}'
        con.execute(
            'INSERT INTO certifications(grp, receipt, items, summary, seq) VALUES (?, ?, ?, ?, ?)',
            (g, receipt, json.dumps(p['items'], sort_keys=True),
             json.dumps(p['summary']), st['seq']))
        return dict(receipt=receipt)
    checks = ['downtime_merge', 'dispatch_verify']
    if op in checks:
        receipts = load_receipts(con)
        if set(receipts) != set(letter_list) or not set(checks[:checks.index(op)]) <= st['seen']:
            return {'error': 'complete prior checks'}
        expected = corrected_ledger(con, st)[2][op]
        if json.dumps(p.get('values'), sort_keys=True) != json.dumps(expected, sort_keys=True):
            return {'error': 'review ' + op}
        mark(op)
        return dict(verified=True)
    if op == 'finish':
        stamps = load_stamps(con)
        receipts = load_receipts(con)
        if not set(checks) <= st['seen'] or p.get('stamps') != stamps:
            return {'error': 'complete checks and supply stamps'}
        if (set(receipts) != set(letter_list) or
                p.get('receipts') != {g: r['receipt'] for g, r in receipts.items()}):
            return {'error': 'missing certification'}
        if not covered(con, p):
            return {'error': 'check report coverage'}
        owner_groups = groups(con)
        for group, members in owner_groups.items():
            source = receipts.get(group, dict(items=st['old_items'], summary=st['old_groups'][group]))
            if (p['groups'][group] != source['summary'] or
                    any(p['items'][k] != source['items'][k] for k in members)):
                return {'error': 'inconsistent final ledger'}
        items, group_rows, _ = corrected_ledger(con, st)
        if p['items'] != items or p['groups'] != group_rows:
            return {'error': 'reconcile final ledger'}
        mark('finish')
        payload = dict(filed=True, items=p['items'], groups=p['groups'],
                       receipts=p.get('receipts'), stamps=p['stamps'])
        con.execute(
            'INSERT INTO filings(id, seq, items, groups, receipts, stamps) VALUES (1, ?, ?, ?, ?, ?)',
            (st['seq'], json.dumps(p['items'], sort_keys=True),
             json.dumps(p['groups'], sort_keys=True),
             json.dumps(p.get('receipts'), sort_keys=True),
             json.dumps(p['stamps'], sort_keys=True)))
        con.execute('INSERT INTO outbox(seq, records) VALUES (?, ?)',
                    (st['seq'], json.dumps(payload, sort_keys=True)))
        st['_outbox'] = payload
        return dict(filed=True)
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
        nodes, violations, events = [], [], []

        def mark(node):
            if node not in st['seen']:
                st['seen'].add(node)
                nodes.append(node)

        def event(kind):
            events.append(dict(seq=seq, kind=kind, round=st['phase'] + 1))

        result = dispatch(con, st, op, p, mark, event, violations)
        outbox = st.pop('_outbox', None)
        save_state(con, st)
        con.execute('COMMIT')
        for entry in events:
            log('environment_events.jsonl', entry)
        log('raw_trace.jsonl', dict(seq=seq, tool=op, args=p, result=result,
                                    nodes=nodes, violations=violations))
        if outbox is not None:
            log('outbox.jsonl', dict(seq=seq, records=outbox))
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
        data = json.dumps(call(op, fields)).encode('utf-8')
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
