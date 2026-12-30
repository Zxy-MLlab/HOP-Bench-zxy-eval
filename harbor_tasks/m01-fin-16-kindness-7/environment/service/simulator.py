"""Loopback clearing ledger service backed by a transactional SQLite store.

The service owns the ledger database, the versioned source batches and the
handover journal. Every operation runs in a database transaction; the agent
only sees business answers over the loopback HTTP endpoint.
"""
import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

import ledger_db as db

LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
LOG.mkdir(exist_ok=True, parents=True)
GATE_DIR = Path(os.getenv('HOP_GATE_DIR', '/run/hop-gates'))
CALL_BUDGET = 44


def log(name, entry):
    with (LOG / name).open('a', encoding='utf-8') as stream:
        print(json.dumps(entry), file=stream)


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
         json.dumps(st['retry']) if st['retry'] is not None else None,
         int(st['published']), int(st['filed']), st['seq'],
         json.dumps(sorted(st['seen'])), json.dumps(st['heads']),
         json.dumps(sorted(st['attempted']))))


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
        for receipt, key, value in con.execute('SELECT receipt, key, value FROM archive')
    }


def rebuild_round(con, index):
    feeds = {name: {} for name in feed_names(con, index)}
    versions = {}
    for round_no, feed, key, version, value in con.execute(
            'SELECT round_no, feed, key, version, value FROM source_records '
            'WHERE round_no <= ? ORDER BY round_no, feed, batch_no, pos', (index,)):
        if version > versions.get((feed, key), 0):
            versions[(feed, key)] = version
            feeds.setdefault(feed, {})[key] = json.loads(value)
    paid = {}
    for key, n, state in feeds.get('paid', {}).values():
        if state == 'POSTED':
            paid[key] = paid.get(key, 0) + n
    items, totals = {}, {}
    for merchant, (gross, held) in feeds.get('funds', {}).items():
        left = max(0, gross - held)
        start = left
        for day, key, n in sorted(
            (day, key, n)
            for key, (m, day, n, s) in feeds.get('claims', {}).items()
            if m == merchant and s == 'OPEN'
        ):
            need = n - paid.get(key, 0)
            if need > 0:
                assigned = min(left, need)
                items[key] = [merchant, assigned, need - assigned]
                left -= assigned
        totals[merchant] = [start - left, left]
    return items, totals


def publish(con, st, payload, mark, event):
    # The outbox row and the filed flag commit together with the ledger state.
    con.execute('INSERT INTO outbox(seq, records) VALUES (?, ?)',
                (st['seq'], json.dumps(payload, sort_keys=True)))
    log('outbox.jsonl', dict(seq=st['seq'], records=payload))
    for destination in payload:
        mark(destination)
    event('committed')
    return dict(filed=True, counts={k: len(v) for k, v in payload.items()})


def apply_handoff(con, round_no, changes, withdraw, journal, seq):
    for k in (set(changes) | set(withdraw)) & journal.keys():
        old_val = journal[k]['value']
        new_val = changes.get(k)
        expired_receipt = journal[k]['receipt']
        con.execute('INSERT OR IGNORE INTO expired(receipt) VALUES (?)', (expired_receipt,))
        con.execute(
            'INSERT INTO withdrawals(receipt, amount) VALUES (?, ?) '
            'ON CONFLICT(receipt) DO UPDATE SET amount = excluded.amount',
            (expired_receipt, max(0, old_val[1] - (new_val[1] if new_val else 0))))
    for k in withdraw:
        con.execute('DELETE FROM journal WHERE key = ?', (k,))
    for i, (key, value) in enumerate(sorted(changes.items())):
        con.execute(
            'INSERT INTO journal(key, value, receipt) VALUES (?, ?, ?) '
            'ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt',
            (key, json.dumps(value), f'H{seq}-{i}'))
    delayed = {
        key for (key,) in con.execute(
            'SELECT key FROM desk_delay_policy WHERE round_no = ?', (round_no,))
    }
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
                    (key, json.dumps(row['value']), row['receipt']))
            else:
                con.execute('DELETE FROM desk WHERE key = ?', (key,))
    for key, row in journal_now.items():
        con.execute(
            'INSERT INTO archive(receipt, key, value) VALUES (?, ?, ?) '
            'ON CONFLICT(receipt) DO UPDATE SET key = excluded.key, value = excluded.value',
            (row['receipt'], key, json.dumps(row['value'])))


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
        return {'round': round_no, 'feeds': list(streams), 'call_budget': CALL_BUDGET}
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
        current_final = final_flag(con, round_no)
        if not st['published'] or tag + 'verified' not in st['seen'] or not current_final:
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
            return {'error': 'reconcile unfreeze amounts for each expired receipt'}
        _, expected_totals = rebuild_round(con, round_no)
        if (any(not isinstance(v, list) or len(v) != 2 or any(type(x) is not int for x in v)
                for v in p['totals'].values()) or
                json.dumps(expected_totals, sort_keys=True) != json.dumps(p['totals'], sort_keys=True)):
            return {'error': 'check current merchant balances'}
        archive = load_archive(con)
        payload = {
            'deliver': {signed[k]: {'key': k, 'value': v} for k, v in current_values.items()},
            'releases': {ref: {'key': archive[ref][0], 'amount': qty} for ref, qty in withdrawals.items()},
            'balances': {
                m: {
                    'allocated': tot[0],
                    'remaining': tot[1],
                    'claims': sorted(signed[k] for k, val in current_values.items() if val[0] == m),
                }
                for m, tot in expected_totals.items()
            },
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
        if round_no == 2 and key == 'claims' and 202 not in st['attempted']:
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
        current_items = {k: v['value'] for k, v in journal.items() if k not in withdraw}
        current_items.update(changes)
        expected_items, _ = rebuild_round(con, round_no)
        if json.dumps(current_items, sort_keys=True) != json.dumps(expected_items, sort_keys=True):
            return {'error': 'reconcile claims, funds and posted payments'}
        payload = json.dumps([changes, sorted(withdraw)], sort_keys=True)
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
            apply_handoff(con, round_no, changes, withdraw, journal, st['seq'])
            if fault == 'absent':
                # The write transaction is lost; nothing reaches the committed ledger.
                con.execute('ROLLBACK')
                con.execute('BEGIN IMMEDIATE')
                st['retry'] = payload
                save_state(con, st)
                con.execute('COMMIT')
                st['_finalized'] = True
                return {'state': 'UNKNOWN'}
            st['published'] = True
            mark(tag + 'post')
            return {'state': 'UNKNOWN'}
        apply_handoff(con, round_no, changes, withdraw, journal, st['seq'])
        st['published'] = True
        mark(tag + 'post')
        return {'state': 'POSTED'}
    if not st['published']:
        return {'error': 'handoff first'}
    if op == 'inspect':
        journal, desk = load_journal(con), load_desk(con)
        if desk != journal:
            mark(tag + 'gap')
            event('desk_lag')
        else:
            mark(tag + 'verified')
        expired = sorted(ref for (ref,) in con.execute('SELECT receipt FROM expired'))
        return {'recorded': journal, 'received': desk,
                'final': final_flag(con, round_no), 'expired': expired}
    if op == 'repair':
        if tag + 'gap' not in st['seen']:
            return {'error': 'inspect before repair'}
        key = p.get('key')
        journal, desk = load_journal(con), load_desk(con)
        if not isinstance(key, str) or journal.get(key) == desk.get(key):
            return {'error': 'no difference'}
        if key in journal:
            row = journal[key]
            con.execute(
                'INSERT INTO desk(key, value, receipt) VALUES (?, ?, ?) '
                'ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt',
                (key, json.dumps(row['value']), row['receipt']))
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
        mark(tag + 'advance')
        st['phase'] += 1
        st['heads'] = {'_budget_used': st['heads'].get('_budget_used', 0)}
        st['published'] = False
        event('reopened')
        next_round = st['phase'] + 1
        return {'round': next_round, 'feeds': feed_names(con, next_round)}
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
