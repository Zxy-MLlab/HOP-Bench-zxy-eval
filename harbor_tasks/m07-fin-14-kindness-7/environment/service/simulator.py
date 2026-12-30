"""Loopback rebate batch closing service backed by a transactional SQLite ledger.

Source pages, latest evidence, saved drafts, queued runs, desk receipts,
confirmations, postings, filings and the call journal live in one database
file. Every operation runs in a transaction; the agent only sees business
answers over the loopback HTTP endpoint.
"""
import json
import os
import sys
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger_db as db
import recovery

LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
LOG.mkdir(exist_ok=True, parents=True)


def log(name, entry):
    with (LOG / name).open('a', encoding='utf-8') as stream:
        print(json.dumps(entry), file=stream)


def load_state(con):
    row = con.execute(
        'SELECT seq, seen, wave, page, cursor, seal, draft_id, run_id, closed, repair_desk '
        'FROM service_state WHERE id = 1').fetchone()
    return dict(seq=row[0], seen=set(json.loads(row[1])), wave=row[2], page=row[3],
                cursor=row[4], seal=row[5], draft_id=row[6], run_id=row[7],
                closed=bool(row[8]), repair=row[9])


def save_state(con, st):
    con.execute(
        'UPDATE service_state SET seq = ?, seen = ?, wave = ?, page = ?, cursor = ?, '
        'seal = ?, draft_id = ?, run_id = ?, closed = ?, repair_desk = ? WHERE id = 1',
        (st['seq'], json.dumps(sorted(st['seen'])), st['wave'], st['page'], st['cursor'],
         st['seal'], st['draft_id'], st['run_id'], int(st['closed']), st['repair']))


def jobs_map(con):
    return {key: dict(need=need, unit=unit, priority=priority, rate=rate, merchant=merchant, locked=locked)
            for key, need, unit, priority, rate, merchant, locked in con.execute(
                'SELECT key, need, unit, priority, rate, merchant, locked FROM jobs ORDER BY ord')}


def limits_map(con):
    return {desk: amount for desk, amount in con.execute(
        'SELECT desk, amount FROM limits ORDER BY ord')}


def load_latest(con, table='latest_sources'):
    return {(key, source): dict(version=version, attempt=attempt, id=row_id,
                                status=status, value=value)
            for key, source, version, attempt, row_id, status, value in con.execute(
                'SELECT key, source, version, attempt, row_id, status, value FROM ' + table)}


def authoritative(latest, jobs, limits, caps):
    remaining, room = limits.copy(), caps.copy()
    result, ceilings = {}, {}
    # Protected claims in every region are debited before any discretionary amount.
    for key, job in jobs.items():
        x, y = (latest[key, src] for src in 'AB')
        if 'SCOPE_DENIED' in (x['status'], y['status']):
            result[key] = [x['id'], y['id'], 'HOLD', None]
            continue
        eligible = min(job['need'], max(0, x['value'] - y['value']) * job['rate'] // 10000)
        ceilings[key] = eligible - eligible % job['unit']
        reserved = min(job['locked'], ceilings[key])
        remaining[key.split('/')[0]] -= reserved
        room[job['merchant']] -= reserved
        result[key] = [x['id'], y['id'], None, reserved]

    def precedence(key):
        desk, number = key.split('/')
        return jobs[key]['priority'], int(number), desk

    for key in sorted(ceilings, key=precedence):
        job = jobs[key]
        desk, merchant = key.split('/')[0], job['merchant']
        reserved = result[key][3]
        extra = min(ceilings[key] - reserved, remaining[desk], room[merchant])
        extra -= extra % job['unit']
        remaining[desk] -= extra
        room[merchant] -= extra
        q = reserved + extra
        result[key][2:] = ['FULL' if q == job['need'] else 'PART' if q else 'ZERO', q]
    return result


def draft_lines(con, draft_id):
    row = con.execute('SELECT lines FROM drafts WHERE id = ?', (draft_id,)).fetchone()
    return json.loads(row[0])


def run_lines(con, run_id):
    row = con.execute('SELECT lines FROM runs WHERE run_id = ?', (run_id,)).fetchone()
    return json.loads(row[0])


def load_receipts(con, owner):
    out = []
    for desk, run_id, step, state, ticket, lines in con.execute(
            'SELECT desk, run_id, step, state, ticket, lines FROM receipts '
            'WHERE owner_desk = ? ORDER BY ord', (owner,)):
        item = dict(run=run_id, desk=desk, step=step, state=state, ticket=ticket)
        if lines is not None:
            item['lines'] = json.loads(lines)
        out.append(item)
    return out


def dispatch(con, st, op, p, seq, mark, event, violations):
    def err(message, code=None):
        if code:
            violations.append(code)
        return dict(error=message)

    def token(prefix):
        return f'{prefix}-{seq}'

    limits = limits_map(con)
    if op in ('poll', 'confirm', 'repair') and (
            not isinstance(p.get('desk'), str) or p['desk'] not in limits):
        return err('unknown_resource', 'unknown_resource')
    if op == 'archive':
        row = con.execute(
            'SELECT run_id, archive, acks, delta, summary, merchants, ticket, clearing FROM filings WHERE id=1'
        ).fetchone()
        if not st['closed'] or not row or (p.get('run'), p.get('archive')) != row[:2]:
            return err('check run and archive')
        mark('archive')
        return dict(run=row[0], archive=row[1], acks=json.loads(row[2]),
                    delta=json.loads(row[3]), summary=json.loads(row[4]), merchants=json.loads(row[5]),
                    ticket=row[6], clearing=json.loads(row[7]))
    if st['closed']:
        return err('already closed', 'duplicate_close' if op == 'close' else None)
    jobs = jobs_map(con)
    caps = dict(con.execute("SELECT merchant, amount FROM merchant_caps"))
    if op == 'open':
        mark('open')
        return dict(jobs=jobs, limits=limits, merchant_caps=caps, cursor=st['cursor'], seal=st['seal'])
    if 'open' not in st['seen']:
        return err('open first')
    if op == 'pull':
        if not st['cursor'] or p.get('cursor') != st['cursor']:
            return err('check cursor')
        wave, index = st['wave'], st['page']
        total = con.execute(
            'SELECT count(*) FROM source_pages WHERE round = ?', (wave,)).fetchone()[0]
        raw = con.execute(
            'SELECT key, source, version, attempt, row_id, status, value FROM source_pages '
            'WHERE round = ? AND page = ? ORDER BY pos', (wave, index)).fetchall()
        more = (index + 1) * 8 < total
        mark(f'page/{wave}/{index}')
        rows = []
        for key, source, version, attempt, row_id, status, value in raw:
            rows.append(dict(key=key, source=source, version=version, attempt=attempt,
                             id=row_id, status=status, value=value))
            label = key + source
            old = con.execute(
                'SELECT version, attempt, row_id FROM latest_sources '
                'WHERE key = ? AND source = ?', (key, source)).fetchone()
            if status == 'SCOPE_DENIED':
                event('denied', label)
            if old and (old[0], old[1]) >= (version, attempt):
                event('late' if row_id != old[2] else 'duplicate', label)
            else:
                con.execute(
                    'INSERT INTO latest_sources(key, source, version, attempt, row_id, '
                    'status, value) VALUES (?, ?, ?, ?, ?, ?, ?) '
                    'ON CONFLICT(key, source) DO UPDATE SET version = excluded.version, '
                    'attempt = excluded.attempt, row_id = excluded.row_id, '
                    'status = excluded.status, value = excluded.value',
                    (key, source, version, attempt, row_id, status, value))
        st['page'] = index + 1
        st['cursor'] = token('C') if more else None
        if not more:
            st['seal'] = token('S')
        return dict(rows=rows, cursor=st['cursor'], seal=st['seal'])
    if op in ('draft', 'publish'):
        stage = op == 'draft'
        if stage != (st['wave'] == 0) or not st['seal']:
            return err('wrong phase or incomplete stream')
        if p.get('seal') != st['seal']:
            return err('wrong seal', 'stale_seal')
        if not stage and p.get('draft') != st['draft_id']:
            return err('wrong draft')
        if st['run_id']:
            return err('already queued', 'repeat_publish')
        lines = p.get('lines')
        if not isinstance(lines, dict) or set(lines) != set(jobs):
            return err('need all keys')
        latest = load_latest(con)
        for key, row in lines.items():
            if not isinstance(row, list) or len(row) != 4:
                return err('line format')
            a, b, status, q = row
            pair = [latest[key, src] for src in 'AB']
            if [a, b] != [r['id'] for r in pair]:
                return err('obsolete or mismatched source', 'stale_source')
            if any(r['status'] == 'SCOPE_DENIED' for r in pair):
                if status != 'HOLD' or q is not None:
                    return err('denied source', 'denied_as_value')
            elif (status not in ('FULL', 'PART', 'ZERO') or type(q) is not int
                  or not 0 <= q <= jobs[key]['need']):
                return err('check line values')
        if lines != authoritative(latest, jobs, limits, caps):
            return err('allocation does not match priority and eligibility')
        if stage:
            con.execute('DELETE FROM baseline_sources')
            con.execute(
                'INSERT INTO baseline_sources(key, source, version, attempt, row_id, '
                'status, value) SELECT key, source, version, attempt, row_id, status, value '
                'FROM latest_sources')
            con.execute('DELETE FROM period_posting')
            for key, row in lines.items():
                con.execute(
                    'INSERT INTO period_posting(key, provisional, reversal, posted) '
                    'VALUES (?, ?, 0, 0)', (key, row[3] or 0))
            mark('provisional')
            mark('draft')
            draft_id = token('D')
            con.execute('INSERT INTO drafts(id, lines, seq) VALUES (?, ?, ?)',
                        (draft_id, json.dumps(lines, sort_keys=True), seq))
            st.update(wave=1, cursor=token('C'), seal=None, page=0, draft_id=draft_id)
            event('revision', 'all')
            return dict(status='SAVED', draft=st['draft_id'], cursor=st['cursor'])
        initial = draft_lines(con, st['draft_id'])
        provisional = {key: value for key, value in con.execute(
            'SELECT key, provisional FROM period_posting')}
        for key, row in lines.items():
            if row == initial[key]:
                continue
            con.execute(
                'UPDATE period_posting SET reversal = ?, posted = ? WHERE key = ?',
                (-provisional[key], row[3] or 0, key))
        mark('settle_period')
        mark('publish')
        run_id = token('R')
        con.execute('INSERT INTO runs(run_id, draft_id, lines, seq) VALUES (?, ?, ?, ?)',
                    (run_id, st['draft_id'], json.dumps(lines, sort_keys=True), seq))
        st['run_id'] = run_id
        event('queued', 'all')
        return dict(status='QUEUED', run=st['run_id'])
    if not st['run_id'] or p.get('run') != st['run_id']:
        return err('check run')
    desk = p.get('desk')
    if op == 'poll':
        i = con.execute('SELECT count FROM desk_polls WHERE desk = ?', (desk,)).fetchone()[0]
        wait = con.execute(
            'SELECT pending_polls FROM desk_wait WHERE desk = ?', (desk,)).fetchone()[0]
        if i < wait:
            mark(f'pending/{desk}/{i}')
            con.execute('UPDATE desk_polls SET count = ? WHERE desk = ?', (i + 1, desk))
            event('old_receipt', desk)
            return dict(status='PENDING', receipts=[dict(
                run=st['draft_id'], desk=desk, step=99, state='DONE', ticket=token('OLD'))])
        published = run_lines(con, st['run_id'])
        controls = dict(con.execute("SELECT k,v FROM meta WHERE k IN ('drift','hint')"))
        def settlement(step):
            # Each row is an independent late posting. Only an accepted patch
            # advances the settlement step, so polling alone cannot fix it.
            lines = {k: v for k, v in published.items() if k.startswith(desk + '/')}
            late = con.execute('SELECT key FROM desk_lag WHERE desk=? AND ord=?',
                               (desk, step - 2)).fetchone()
            if controls['drift'] == '1' and late:
                lines[late[0]] = draft_lines(con, st['draft_id'])[late[0]]
                event('partial_apply' if step == 2 else 'late_settlement', late[0])
            return lines

        if i == wait:
            mark('active/' + desk)
            con.execute('UPDATE desk_polls SET count = ? WHERE desk = ?', (i + 1, desk))
            active_lines = settlement(2)
            active = dict(run=st['run_id'], desk=desk, step=2, state='DONE',
                          ticket=token('T'), lines=active_lines)
            prior = dict(run=st['run_id'], desk=desk, step=1, state='DONE',
                         ticket=token('T1'))
            other = dict(run=st['run_id'], desk={'A': 'C', 'B': 'A', 'C': 'B'}[desk],
                         step=4, state='DONE', ticket=token('COPY'))
            old = dict(run=st['draft_id'], desk=desk, step=99, state='DONE',
                       ticket=token('OLD'))
            rows = [old, active, other, prior] if wait == 1 else [other, prior, active, old]
            for ord_no, item in enumerate(rows):
                con.execute(
                    'INSERT INTO receipts(owner_desk, ord, desk, run_id, step, state, ticket, '
                    'lines, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (desk, float(ord_no), item['desk'], item['run'], item['step'],
                     item['state'], item['ticket'],
                     json.dumps(item['lines'], sort_keys=True) if 'lines' in item else None,
                     seq))
            event('late_step', desk)
        if st['repair'] == desk:
            previous = con.execute('SELECT max(step) FROM receipts WHERE owner_desk=? AND desk=? AND run_id=?',
                                   (desk, desk, st['run_id'])).fetchone()[0]
            step = previous + 1
            lines = settlement(step)
            mark(('late_readback/' if step == 3 else 'verified/') + desk)
            st['repair'] = None
            con.execute(
                'INSERT INTO receipts(owner_desk, ord, desk, run_id, step, state, ticket, '
                'lines, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (desk, 1 / step, desk, st['run_id'], step, 'DONE', token('T'),
                 json.dumps(lines, sort_keys=True), seq))
        receipts = load_receipts(con, desk)
        result = dict(status='READY', receipts=receipts)
        if controls['hint'] == '1':
            latest = max((r for r in receipts if r['desk'] == desk and r['run'] == st['run_id']),
                         key=lambda r: r['step'])
            result['differing_keys'] = sorted(k for k, v in latest['lines'].items() if v != published[k])
        return result
    if op in ('confirm', 'repair'):
        ready = con.execute(
            'SELECT count(*) FROM receipts WHERE owner_desk = ?', (desk,)).fetchone()[0]
        if not ready:
            return err('poll until ready')
        candidates = con.execute(
            'SELECT step, ticket, lines FROM receipts WHERE owner_desk = ? AND desk = ? '
            'AND run_id = ?', (desk, desk, st['run_id'])).fetchall()
        if not candidates:
            raise ValueError('no active receipt')
        step, ticket, active_raw = max(candidates, key=lambda r: r[0])
        if p.get('ticket') != ticket:
            return err('wrong ticket', 'wrong_receipt')
        if st['repair'] == desk:
            return err('read back the repair')
        published = run_lines(con, st['run_id'])
        active_lines = json.loads(active_raw)
        drift = {key: value for key, value in published.items()
                 if key.startswith(desk + '/') and active_lines[key] != value}
        if op == 'repair':
            if not drift or json.dumps(p.get('patch'), sort_keys=True) != json.dumps(drift, sort_keys=True):
                return err('provide only differing lines')
            st['repair'] = desk
            mark(('repair/' if step == 2 else 'late_repair/') + desk)
            return dict(status='QUEUED')
        if drift:
            return err('readback differs')
        existing = con.execute('SELECT ack FROM acks WHERE desk = ?', (desk,)).fetchone()
        if existing is None:
            ack = token('ACK')
            con.execute('INSERT INTO acks(desk, ack, seq) VALUES (?, ?, ?)', (desk, ack, seq))
            mark('confirm/' + desk)
        else:
            ack = existing[0]
        return dict(ack=ack)
    if op in ('arrears','collect','statement','amend','close'):
        acks = dict(con.execute('SELECT desk, ack FROM acks'))
        if set(acks) != set(limits):
            return err('missing confirmation')
        policy, late = [json.loads(con.execute('SELECT v FROM meta WHERE k=?', (k,)).fetchone()[0])
                        for k in ('recovery','late_payments')]
        controls = dict(con.execute("SELECT k,v FROM meta WHERE k IN ('drift','hint')"))
        run = st['run_id']
        current = con.execute(
            'SELECT version, batch, book, voids FROM recovery_books WHERE run_id=? ORDER BY version DESC LIMIT 1',
            (run,)).fetchone()
        if op == 'arrears':
            if p.get('acks') != acks:
                return err('check desk acknowledgements')
            mark('arrears')
            return dict(snapshot='H-'+run, **policy)
        if 'arrears' not in st['seen']:
            return err('obtain payment history first')
        if op in ('collect','amend'):
            amend = op == 'amend'
            voids = []
            if amend:
                if (not current or current[0] != 0 or 'reopened' not in st['seen'] or
                        p.get('batch') != current[1] or p.get('revision') != 'X-'+current[1]):
                    return err('check outstanding revision')
            elif current or p.get('snapshot') != 'H-'+run:
                return err('check settlement snapshot')
            book = p.get('book')
            previous = json.loads(current[2]) if amend else None
            if not recovery.admissible(book, policy, late if amend else [], run_lines(con,run), jobs, previous):
                return err('invalid journal structure or balances')
            if amend:
                voids = recovery.reversals(previous, book)
                if not recovery.same(p.get('voids'),voids):
                    return err('check reversal journal')
            batch = token('K')
            con.execute('INSERT INTO recovery_books VALUES (?,?,?,?,?)',
                        (int(amend),run,batch,json.dumps(book),json.dumps(voids)))
            mark(op)
            return dict(status='SAVED',batch=batch)
        if not current:
            return err('recovery not posted')
        version,batch,raw,raw_voids = current
        book = json.loads(raw)
        if op == 'statement':
            if p.get('batch') != batch:
                return err('check current batch')
            if not version and controls['drift']=='1':
                mark('reopened')
                event('payment_reversal',batch)
                reply = dict(status='REOPENED',batch=batch,book=book,revision='X-'+batch,payments=late)
                if controls['hint']=='1':
                    original = {}
                    for row in policy['payments']:
                        if row['id'] not in original or row['version']>original[row['id']]['version']:
                            original[row['id']]=row
                    reply['changed_debts']=sorted({r['debt'] for r in late
                        if r['id'] not in original or r['version']>original[r['id']]['version']})
                return reply
            mark('statement')
            return dict(status='POSTED',batch=batch,book=book,voids=json.loads(raw_voids),ticket='V-'+batch)
        if ('statement' not in st['seen'] or p.get('ticket')!='V-'+batch or
                version!=int(controls['drift'])):
            return err('verify current recovery statement')
    if op == 'close':
        acks = {desk: ack for desk, ack in con.execute('SELECT desk, ack FROM acks')}
        if set(acks) != set(limits) or p.get('acks') != acks:
            return err('missing confirmation')
        # Signing records the declared figures. Only the independent audit
        # compares them to the allocation and collection ledgers.
        if set(p) != {'run', 'acks', 'ticket', 'summary', 'delta', 'merchants', 'clearing'}:
            return err('check filing fields')
        for field, keys, width in [('delta', jobs, None), ('summary', limits, 5),
                                   ('clearing', limits, 5), ('merchants', caps, 6)]:
            if not isinstance(p[field], dict) or set(p[field]) != set(keys):
                return err('incomplete ' + field)
            for row in p[field].values():
                if width is None:
                    if row is not None and type(row) is not int:
                        return err('check delta types')
                elif (not isinstance(row, list) or len(row) != width or
                      any(type(x) is not int or x < 0 for x in row)):
                    return err('check row format in ' + field)
        initial = draft_lines(con, st['draft_id'])
        published = run_lines(con, st['run_id'])
        if (initial != authoritative(load_latest(con, 'baseline_sources'), jobs, limits, caps)
                or published != authoritative(load_latest(con), jobs, limits, caps)):
            return err('recheck both allocations')
        for key, amount, reversal, posted in con.execute(
                'SELECT key, provisional, reversal, posted FROM period_posting'):
            if amount + reversal + posted != (published[key][3] or 0):
                return err('period imbalance')
        mark('close')
        st['closed'] = True
        archive = token('F')
        con.execute(
            'INSERT INTO filings(id, run_id, acks, delta, summary, merchants, ticket, clearing, archive, seq) '
            'VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (st['run_id'], json.dumps(p['acks'], sort_keys=True),
             json.dumps(p['delta'], sort_keys=True), json.dumps(p['summary'], sort_keys=True),
             json.dumps(p['merchants'], sort_keys=True), p['ticket'],
             json.dumps(p['clearing'], sort_keys=True), archive, seq))
        return dict(status='CLOSED', archive=archive)
    return err('unknown operation')


def call(op, p):
    if op == 'ready':
        return {'ready': True}
    con = db.connect()
    try:
        con.execute('BEGIN IMMEDIATE')
        st = load_state(con)
        st['seq'] += 1
        seq = st['seq']
        nodes, events, violations = [], [], []

        def mark(node):
            if node not in st['seen']:
                st['seen'].add(node)
                nodes.append(node)

        def event(kind, key):
            events.append(dict(seq=seq, kind=kind, key=key))

        result = dispatch(con, st, op, p, seq, mark, event, violations)
        save_state(con, st)
        trace = dict(seq=seq, tool=op, args=p, result=result, nodes=nodes, violations=violations)
        con.execute('INSERT INTO journal(seq, trace, events) VALUES (?, ?, ?)',
                    (seq, json.dumps(trace), json.dumps(events)))
        con.execute('COMMIT')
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
