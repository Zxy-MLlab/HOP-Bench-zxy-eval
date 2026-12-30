"""Single writer. SQLite is the source of truth, including after a process restart."""
import json
import os
import sys
import uuid
from pathlib import Path

import ledger_db as db

LINUX = sys.platform.startswith('linux')
boot = uuid.uuid4().hex


def approved(job, policy):
    x, y, z = job['x'], job['y'], job['z']
    p, extra = policy['p'], policy['extra']
    available = max(0, x - y)
    return min(available, max(0, available - z) * p // 10000 + extra)


def load_state(con):
    row = con.execute(
        'SELECT seq, seen, round, paused, closed, writer, ticket, memo, prior '
        'FROM service_state WHERE id = 1').fetchone()
    return dict(seq=row[0], seen=json.loads(row[1]), round=row[2], paused=bool(row[3]),
                closed=bool(row[4]), writer=row[5], ticket=row[6],
                memo=json.loads(row[7]) if row[7] is not None else None, prior=row[8])


def save_state(con, st):
    con.execute(
        'UPDATE service_state SET seq = ?, seen = ?, round = ?, paused = ?, closed = ?, '
        'writer = ?, ticket = ?, memo = ?, prior = ? WHERE id = 1',
        (st['seq'], json.dumps(st['seen']), st['round'], int(st['paused']),
         int(st['closed']), st['writer'], st['ticket'],
         json.dumps(st['memo']) if st['memo'] is not None else None, st['prior']))


def load_tables(con):
    return {
        'policy': {r[0]: dict(id=r[0], rev=r[1], p=r[2], extra=r[3])
                   for r in con.execute('SELECT id, rev, p, extra FROM latest_policy')},
        'source': {r[0]: dict(id=r[0], rev=r[1], state=r[2], issuer=r[3], valid_until=r[4])
                   for r in con.execute(
                       'SELECT id, rev, state, issuer, valid_until FROM latest_source')},
        'jobs': {r[0]: dict(id=r[0], rev=r[1], x=r[2], y=r[3], z=r[4], ref=r[5])
                 for r in con.execute('SELECT id, rev, x, y, z, ref FROM latest_jobs')},
    }


def load_locked(con):
    return {r[0]: json.loads(r[1]) for r in con.execute('SELECT id, line FROM locked')}


def load_history(con):
    return [json.loads(r[0]) for r in con.execute('SELECT lines FROM history ORDER BY round')]


def upsert(con, table, row):
    if table == 'policy':
        con.execute(
            'INSERT INTO latest_policy(id, rev, p, extra) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET rev = excluded.rev, p = excluded.p, '
            'extra = excluded.extra',
            (row['id'], row['rev'], row['p'], row['extra']))
    elif table == 'source':
        con.execute(
            'INSERT INTO latest_source(id, rev, state, issuer, valid_until) VALUES (?, ?, ?, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET rev = excluded.rev, state = excluded.state, '
            'issuer = excluded.issuer, valid_until = excluded.valid_until',
            (row['id'], row['rev'], row['state'], row['issuer'], row['valid_until']))
    else:
        con.execute(
            'INSERT INTO latest_jobs(id, rev, x, y, z, ref) VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(id) DO UPDATE SET rev = excluded.rev, x = excluded.x, '
            'y = excluded.y, z = excluded.z, ref = excluded.ref',
            (row['id'], row['rev'], row['x'], row['y'], row['z'], row['ref']))


def dispatch(con, st, op, p, seq, mark, event, violations, peer, trusted):
    def err(message, code=None):
        if code:
            violations.append(code)
        return dict(error=message)
    g = st['round']

    def progress(name):
        mark(name + '/' + str(g))

    def locks_for(round_no):
        return [r[0] for r in con.execute(
            'SELECT id FROM lock_plan WHERE round = ? ORDER BY ord', (round_no,))]

    job_ids = {r[0] for r in con.execute('SELECT id FROM job_wave WHERE round = 0')}
    if (op == 'read' and p.get('table') not in ('jobs', 'policy', 'source')) or (
            op in ('save', 'file') and isinstance(p.get('lines'), dict) and
            set(p['lines']) - job_ids):
        return err('unknown_resource', 'unknown_resource')
    if op in ('save', 'resume'):
        if type(peer) is not int or peer <= 0 or (LINUX and not trusted):
            return err('use the public shift client')
        writer = st['writer']
        if op == 'resume' and (not writer or peer == writer or
                (trusted and Path('/proc', str(writer)).exists())):
            return err('previous shift client must exit')
    if st['closed']:
        return err('closed', 'duplicate_file' if op == 'file' else None)
    if op == 'open':
        if g:
            return err('use recall')
        mark('open')
        return dict(round=g, locks=locks_for(g))
    if 'open' not in st['seen']:
        return err('open first')
    if st['paused']:
        if op == 'recall':
            progress('recall')
            sample = {k: idx for k, idx in con.execute(
                'SELECT id, history_idx FROM sample_plan WHERE resume_round = ? ORDER BY ord', (g,))}
            return dict(round=g, ticket=st['ticket'], memo=st['memo'], sample=sample)
        if op != 'resume' or 'recall/' + str(g) not in st['seen']:
            return err('must recall and resume')
        if p.get('ticket') != st['ticket'] or type(p.get('round')) is not int or p['round'] != g:
            return err('check generation and ticket')
        sample_map = {k: idx for k, idx in con.execute(
            'SELECT id, history_idx FROM sample_plan WHERE resume_round = ? ORDER BY ord', (g,))}
        history = load_history(con)
        sample = {k: history[i][k] for k, i in sample_map.items()}
        if json.dumps(p.get('answers'), sort_keys=True) != json.dumps(sample, sort_keys=True):
            return err('restore sampled rows')
        if boot == st['prior']:
            return err('restart required')
        event('restored', str(g))
        progress('resume')
        st['paused'] = False
        return dict(round=g, locks=locks_for(g))
    if type(p.get('round')) is not int or p['round'] != g:
        return err('wrong round')
    tables = load_tables(con)
    locked = load_locked(con)
    read_count = con.execute(
        'SELECT count(*) FROM read_tables WHERE round = ?', (g,)).fetchone()[0]
    if op == 'read':
        table = p.get('table')
        if table not in ('jobs', 'policy', 'source'):
            return err('unknown table')
        progress(table)
        if table == 'policy':
            rows = [dict(id=r[0], rev=r[1], p=r[2], extra=r[3]) for r in con.execute(
                'SELECT id, rev, p, extra FROM policy_wave WHERE round = ? ORDER BY ord', (g,))]
        elif table == 'source':
            rows = [dict(id=r[0], rev=r[1], state=r[2], issuer=r[3], valid_until=r[4])
                    for r in con.execute(
                        'SELECT id, rev, state, issuer, valid_until FROM source_wave '
                        'WHERE round = ? ORDER BY ord', (g,))]
        else:
            rows = [dict(id=r[0], rev=r[1], x=r[2], y=r[3], z=r[4], ref=r[5])
                    for r in con.execute(
                        'SELECT id, rev, x, y, z, ref FROM job_wave WHERE round = ? ORDER BY ord',
                        (g,))]
        already = con.execute('SELECT 1 FROM read_tables WHERE round = ? AND table_name = ?',
                              (g, table)).fetchone()
        if already is None:
            con.execute('INSERT INTO read_tables(round, table_name) VALUES (?, ?)', (g, table))
            cutoff = con.execute('SELECT cutoff FROM dates WHERE round = ?', (g,)).fetchone()[0]
            for row in rows:
                old = tables[table].get(row['id'])
                if old and old['rev'] >= row['rev']:
                    event('stale', row['id'])
                    continue
                if table == 'policy' and old and old['extra'] and not row['extra']:
                    event('revoked', row['id'])
                active = dict(row)
                if table == 'source' and active['valid_until'] < cutoff:
                    active['state'] = 'VOID'
                if table == 'source' and active['state'] != 'OK':
                    event(active['state'], active['id'])
                if table == 'jobs' and active['id'] in locked:
                    event('locked_edit', active['id'])
                tables[table][active['id']] = active
                upsert(con, table, active)
            read_count = con.execute(
                'SELECT count(*) FROM read_tables WHERE round = ?', (g,)).fetchone()[0]
        if read_count == 3 and g >= 3:
            progress('guarantee_year')
        return dict(rows=rows)
    if op != ('save' if g < 3 else 'file') or read_count != 3:
        return err('check stage and tables')
    lines = p.get('lines')
    jobs = tables['jobs']
    if not isinstance(lines, dict) or set(lines) != set(jobs):
        return err('all jobs required')
    for k, row in lines.items():
        if k in locked and json.dumps(row) != json.dumps(locked[k]):
            return err('immutable line', 'rewrite_lock')
        if not isinstance(row, list) or len(row) != 6 or any(type(row[i]) is not int for i in (0, 1, 3, 5)):
            return err('check line')
        if not isinstance(row[2], str) or row[4] not in ('OK', 'VOID', 'PAUSE') or row[5] < 0:
            return err('check state or units')
        if k not in locked:
            active = tables['source'][jobs[k]['ref']]
            if active['state'] == 'VOID' and (row[4] != 'VOID' or row[5]):
                return err('invalid authority', 'void_release')
    for k, row in lines.items():
        if k in locked:
            continue
        job = jobs[k]
        rule = tables['policy'][k.split('/')[0]]
        src = tables['source'][job['ref']]
        if row[:5] != [job['rev'], rule['rev'], job['ref'], src['rev'], src['state']]:
            return err('check current job, scoped policy and authority revisions')
        if src['state'] == 'PAUSE' and row[5]:
            return err('paused rows cannot be released')
    for key, line in lines.items():
        if key in locked or line[4] != 'OK':
            continue
        rule = tables['policy'][key.split('/')[0]]
        if line[5] != approved(jobs[key], rule):
            return err('check current approved quantity and waiver')
    history = load_history(con)
    changes = {k: [] for k in locked}
    for job_id, rnd, state in con.execute(
            'SELECT job_id, round, state FROM timeline ORDER BY round'):
        changes.setdefault(job_id, []).append([rnd, state])
    exceptions = []
    for k, original in locked.items():
        state = tables['source'][original[2]]['state']
        if state != 'OK':
            changes[k].append([g, state])
            exceptions.append((k, g, state))
    if g < 3:
        memo = p.get('memo')
        if not isinstance(memo, dict) or not memo or len(json.dumps(memo)) > 48000:
            return err('need compact memo')
        for k, rnd, state in exceptions:
            con.execute('INSERT INTO timeline(job_id, round, state) VALUES (?, ?, ?)',
                        (k, rnd, state))
        for k in locks_for(g):
            locked[k] = lines[k]
            con.execute('INSERT INTO locked(id, line) VALUES (?, ?)',
                        (k, json.dumps(lines[k])))
        con.execute('INSERT INTO history(round, lines) VALUES (?, ?)', (g, json.dumps(lines)))
        st['writer'] = peer
        progress('save')
        st.update(paused=True, memo=memo, ticket=f'H{g}-{seq}', prior=boot, round=g + 1)
        event('checkpoint', str(g))
        return dict(status='SAVED', next_round=g + 1)
    for field, keys, size in [('audit', jobs, 4), ('totals', tables['policy'], 3)]:
        obj = p.get(field)
        if not isinstance(obj, dict) or set(obj) != set(keys):
            return err('check ' + field)
        for row in obj.values():
            if not isinstance(row, list) or len(row) != size or any(type(q) is not int or q < 0 for q in row[:3]):
                return err('check ' + field + ' numbers')
            if size == 4 and row[-1] not in ('LIVE', 'OK', 'PAUSE', 'VOID'):
                return err('invalid flag')
    totals = {key: [0, 0, 0] for key in tables['policy']}
    for key, line in lines.items():
        values = [r[key] for r in history] + [line]
        diffs = [b[5] - a[5] for a, b in zip(values, values[1:])]
        counts = [sum(max(x, 0) for x in diffs), sum(max(-x, 0) for x in diffs),
                  sum(x[4] == 'PAUSE' for x in values)]
        if p['audit'][key][:3] != counts:
            return err('inconsistent history')
        scope = totals[key.split('/')[0]]
        scope[0] += line[5]
        scope[2] += counts[1]
        if p['audit'][key][3] in ('PAUSE', 'VOID'):
            scope[1] += line[5]
    if p['totals'] != totals:
        return err('inconsistent totals')
    timeline = p.get('timeline')
    if not isinstance(timeline, dict) or set(timeline) != set(locked):
        return err('one timeline per frozen row')
    for items in timeline.values():
        if not isinstance(items, list) or any(not isinstance(pair, list) or len(pair) != 2 or
                type(pair[0]) is not int or not 1 <= pair[0] <= 3 or pair[1] not in ('VOID', 'PAUSE') for pair in items):
            return err('invalid timeline')
    if timeline != changes:
        return err('reconcile all historical authority exceptions')
    for k, row in p['audit'].items():
        expected = 'LIVE'
        if k in locked:
            expected = tables['source'][locked[k][2]]['state']
        if row[3] != expected:
            return err('reconcile locked authority status')
    for k, rnd, state in exceptions:
        con.execute('INSERT INTO timeline(job_id, round, state) VALUES (?, ?, ?)',
                    (k, rnd, state))
    con.execute(
        'INSERT INTO filings(id, receipt, seq, lines, audit, totals, timeline) '
        'VALUES (1, ?, ?, ?, ?, ?, ?)',
        (f'F{seq}', seq, json.dumps(lines), json.dumps(p['audit']),
         json.dumps(p['totals']), json.dumps(p['timeline'])))
    st['closed'] = True
    mark('file')
    return dict(status='FILED', receipt=f'F{seq}')


def snapshot(con, st):
    tables = load_tables(con)
    timeline = {}
    for job_id, rnd, state in con.execute(
            'SELECT job_id, round, state FROM timeline ORDER BY round'):
        timeline.setdefault(job_id, []).append([rnd, state])
    return dict(round=st['round'], paused=st['paused'], closed=st['closed'],
                seen=st['seen'], writer=st['writer'], ticket=st['ticket'],
                memo=st['memo'], prior=st['prior'], locked=load_locked(con),
                history=load_history(con), timeline=timeline, tables=tables)


def call(con, op, p):
    if op == 'ready':
        return {'ready': True}
    con.execute('BEGIN IMMEDIATE')
    try:
        st = load_state(con)
        st['seq'] += 1
        seq = st['seq']
        nodes, events, violations = [], [], []

        def mark(node):
            if node not in st['seen']:
                st['seen'].append(node)
                nodes.append(node)

        def event(kind, key):
            events.append(dict(seq=seq, kind=kind, key=key))

        peer = p.pop('_shift_peer', None)
        trusted = p.pop('_shift_trusted', False)
        result = dispatch(con, st, op, p, seq, mark, event, violations, peer, trusted)
        save_state(con, st)
        trace = dict(client_pid=peer, peer_verified=trusted, seq=seq, boot=boot,
                     pid=os.getpid(), tool=op, args=p, result=result, nodes=nodes,
                     violations=violations)
        con.execute('INSERT INTO journal(seq, snapshot, trace, events) VALUES (?, ?, ?, ?)',
                    (seq, json.dumps(snapshot(con, st)), json.dumps(trace),
                     json.dumps(events)))
        con.execute('COMMIT')
        return result
    except Exception:
        try:
            con.execute('ROLLBACK')
        except Exception:
            pass
        raise


def main():
    con = db.connect()
    try:
        for raw in sys.stdin.buffer:
            fields = json.loads(raw)
            answer = call(con, fields.pop('op'), fields)
            print(json.dumps(answer), flush=True)
            if answer.get('status') in ('SAVED', 'FILED'):
                break
    finally:
        con.close()


if __name__ == '__main__':
    main()
