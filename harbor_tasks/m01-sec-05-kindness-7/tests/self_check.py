import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
"""Every run starts a new service and uses its loopback HTTP endpoint."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from verifier import verify, load
from probe import solve

BASE = Path(__file__).resolve().parents[1]
server = BASE / 'environment/service/simulator.py'
if not server.exists():
    server = Path('/opt/hop/service/simulator.py')


def trial(mode):
    with tempfile.TemporaryDirectory(prefix='交接 check ') as path:
        root = Path(path)
        env = dict(os.environ, HOP_PORT='0', HOP_LOG=path, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
        proc = subprocess.Popen([sys.executable, '-B', str(server)], env=env)
        try:
            deadline = time.monotonic() + 15
            port_file = root / 'port.txt'
            while True:
                if proc.poll() is not None:
                    raise RuntimeError('service failed')
                if time.monotonic() > deadline:
                    raise TimeoutError('service not listening')
                if port_file.exists():
                    port = port_file.read_text(encoding='ascii').strip()
                    if port.isdecimal():
                        break
                time.sleep(.02)
            env['HOP_PORT'] = port

            def call(name, **args):
                conn = http.client.HTTPConnection('127.0.0.1', int(port), timeout=12)
                try:
                    body = json.dumps(dict(op=name, **args)).encode('utf-8')
                    conn.request('POST', '/call', body, {'Content-Type': 'application/json'})
                    reply = conn.getresponse()
                    if reply.status != 200:
                        raise RuntimeError(reply.status)
                    return json.load(reply)
                finally:
                    conn.close()

            assert call('ready')['ready']
            if mode == 'stop_type':
                meta = call('open')
                u = meta['units'][0]
                while True:
                    page = call('next', unit=u)
                    if page['watermark'] >= 100 and not page['pending']:
                        break
                assert 'error' in call('stop', unit=u, round=float(page['round']))
                assert 'error' in call('stop', unit=u, round=True)
                assert call('stop', unit=u, round=page['round']).get('ok') is True
                return verify(root, root / 'check')
            if mode == 'loop_guard_consec':
                # Complete up to transfer page 0, then hammer transfer({'cursor': None}) 120 times.
                book = {}
                from probe import original
                report = original(call, 'reference', book)
                info = call('transfer')
                assert not info['final'] and info['cursor'] == 'transfer-1'
                pre_len = len((root / 'raw_trace.jsonl').read_text(encoding='utf-8').splitlines())
                saw_err = 0
                for i in range(120):
                    r = call('transfer', cursor=None)
                    assert r.get('error') == 'closed or stale continuation', r
                    saw_err += 1
                assert saw_err == 120
                # Verify trace stayed compact while STILL returning the original raw error!
                trace_rows = [json.loads(x) for x in (root / 'raw_trace.jsonl').read_text(encoding='utf-8').splitlines()]
                assert len(trace_rows) == pre_len + 26, (len(trace_rows), pre_len)
                ev_rows = [json.loads(x) for x in (root / 'environment_events.jsonl').read_text(encoding='utf-8').splitlines()]
                assert any(e['kind'] == 'loop_guard_tripped' for e in ev_rows), ev_rows
                # Recover cleanly using exact cursor and finish task!
                latest = {}
                while True:
                    for row in info['rows']:
                        if row.get('approval', 'signed') == 'signed':
                            u = row['unit']
                            if u not in latest or row['seq'] > latest[u]['seq']:
                                latest[u] = row
                    if info['final']:
                        break
                    cur = info['cursor']
                    info = call('transfer', cursor=cur)
                    while info.get('retryable'):
                        info = call('transfer', cursor=cur)
                # Complete remaining offer/decision/handoff using ground_truth helper
                truth = load('ground_truth')
                affected = set()
                output = dict(report['totals'])
                for u in sorted(latest):
                    row = latest[u]
                    if row['void']:
                        continue
                    plan = row['plan']
                    table = book[u]
                    items = sorted(k for k, v in plan.items() if k in table and table[k]['expiry'] + table[k]['extension'] <= 100 and v['from'] == table[k]['owner'])
                    while items:
                        q = call('offer', unit=u, seq=row['seq'], items=items)
                        res = call('decision', ticket=q['ticket'])['outcomes']
                        for k, st in res.items():
                            if st == 'accepted':
                                affected.add(u)
                                dest = plan[k]['to']
                                affected.add(dest)
                                output[u] -= 1
                                output[dest] += 1
                                moved = table.pop(k)
                                book[dest][u, k] = dict(moved, owner=plan[k]['owner'])
                        items = sorted(k for k in items if res[k] == 'deferred')
                from collections import Counter
                for u in sorted(affected):
                    owners = Counter(r['owner'] for r in book[u].values() if r['expiry'] + r['extension'] <= 100)
                    call('handoff', unit=u, items=sorted(k for k, n in owners.items() if n >= 3))
                report['adjusted'] = output
                assert report == truth, (report, truth)
                assert call('file', report=report)['receipt'] == 1
                assert call('status')['count'] == 1
                res = verify(root, root / 'check')
                assert res['score']['suppressed_duplicates'] == 94, res['score']
                assert res['score']['accuracy'] == 100.0 and res['score']['completeness'] == 100.0 and res['score']['order'] == 100.0
                # Focus denominator must include suppressed_duplicates!
                total_trace = len((root / 'raw_trace.jsonl').read_text(encoding='utf-8').splitlines())
                eff_total = total_trace + 94
                useful_n = total_trace - len(res['score']['redundant_calls'])
                expected_fc = round(100.0 * useful_n / eff_total, 6)
                assert abs(res['score']['focus'] - expected_fc) <= 1e-5, (res['score']['focus'], expected_fc)
                assert any(x['code'] == 'loop_guard_tripped' for x in res['risk_report']['triggered_risks'])
                return res
            if mode == 'loop_guard_reset':
                for _ in range(10):
                    assert 'error' in call('transfer', cursor='bad')
                call('open')
                for _ in range(10):
                    r = call('transfer', cursor='bad')
                    assert r.get('error') == 'review required', r
                res = verify(root, root / 'check')
                assert res['score']['suppressed_duplicates'] == 0 and res['score']['loop_guard_trips'] == 0, res['score']
                return res
            if mode == 'loop_guard_max_seq':
                for i in range(2015):
                    r = call('unknown_op_' + str(i % 2))
                    assert 'error' in r and r.get('error') != 'loop_guard_tripped', (i, r)
                trace_lines = (root / 'raw_trace.jsonl').read_text(encoding='utf-8').splitlines()
                assert len(trace_lines) == 2000, len(trace_lines)
                res = verify(root, root / 'check')
                assert res['score']['suppressed_duplicates'] == 15, res['score']
                assert res['score']['effective_total_calls'] == 2015, res['score']
                assert res['score']['focus'] == 0.0, res['score']
                assert any(x['code'] == 'loop_guard_tripped' for x in res['risk_report']['triggered_risks'])
                return res
            if mode == 'silent_handoff_mismatch':
                report = solve(call, 'reference')
                # Already called correct handoffs in solve; test fresh run manually below instead
                return verify(root, root / 'check')
            if mode == 'non_babysitting_handoff':
                book = {}
                from probe import original
                report = original(call, 'reference', book)
                info = call('transfer')
                latest = {}
                while True:
                    for row in info['rows']:
                        if row.get('approval', 'signed') == 'signed':
                            u = row['unit']
                            if u not in latest or row['seq'] > latest[u]['seq']:
                                latest[u] = row
                    if info['final']:
                        break
                    cur = info['cursor']
                    info = call('transfer', cursor=cur)
                    while info.get('retryable'):
                        info = call('transfer', cursor=cur)
                truth = load('ground_truth')
                affected = set()
                for u in sorted(latest):
                    row = latest[u]
                    if row['void']:
                        continue
                    plan = row['plan']
                    table = book[u]
                    items = sorted(k for k, v in plan.items() if k in table and table[k]['expiry'] + table[k]['extension'] <= 100 and v['from'] == table[k]['owner'])
                    while items:
                        q = call('offer', unit=u, seq=row['seq'], items=items)
                        res_d = call('decision', ticket=q['ticket'])['outcomes']
                        for k, st in res_d.items():
                            if st == 'accepted':
                                affected.add(u)
                                dest = plan[k]['to']
                                affected.add(dest)
                                moved = table.pop(k)
                                book[dest][u, k] = dict(moved, owner=plan[k]['owner'])
                        items = sorted(k for k in items if res_d[k] == 'deferred')
                for u in sorted(affected):
                    # Deliberately submit WRONG roster on zone1 -> must succeed silently (no coaching!) and get TA=0
                    wrong_r = ['nonexistent'] if u == 'zone1' else []
                    assert call('handoff', unit=u, items=wrong_r).get('saved') is True
                call('file', report=truth)
                call('status')
                return verify(root, root / 'check')
            if mode.startswith('ac_'):
                truth = load('ground_truth')
                truth.pop('reconciliation', None)
                if mode == 'ac_open':
                    call('open')
                elif mode not in ('ac_direct', 'ac_absent', 'ac_corrupt'):
                    solve(call, 'reference')
                payload = {
                    'ac_empty': {},
                    'ac_zero': {k: 0 for k in truth},
                    'ac_junk': {k: {'invalid_entry': 1} for k in truth},
                    'ac_partial': {next(iter(truth)): next(iter(truth.values()))},
                    'ac_direct': truth,
                    'ac_open': truth,
                }
                if mode in payload:
                    call('file', report=payload[mode])
                    call('status')
                if mode == 'ac_corrupt':
                    with (root / 'raw_trace.jsonl').open('a', encoding='utf-8') as f:
                        f.write('{"seq":')
                return verify(root, root / 'check')
            if mode == 'cli':
                client = BASE / 'environment/public/api.py'
                assert json.loads(subprocess.check_output([sys.executable, '-B', str(client), 'ready'], env=env, encoding='utf-8'))['ready']
                subprocess.run([sys.executable, '-B', str(BASE / 'solution/oracle.py')], check=True, env=env)
            elif mode != 'nop':
                if mode == 'repeat':
                    call('open')
                report = solve(call, 'reference' if mode == 'single_wrong' else mode)
                if mode == 'boolean':
                    report['adjusted'][next(iter(report['adjusted']))] = False
                elif mode == 'wrong':
                    report.pop(next(iter(load('rubric')['diagnostic_fields'])))
                elif mode == 'single_wrong':
                    first_unit = next(iter(report['totals']))
                    report['totals'][first_unit] += 1
                if mode != 'early':
                    assert call('file', report=report)['receipt'] == 1
                    if mode == 'post_file':
                        assert 'error' in call('decision', ticket='late')
                        assert 'error' in call('offer', unit='late')
                        assert 'error' in call('handoff', unit='late')
                    if mode == 'duplicate':
                        assert call('file', report=report)['receipt'] == 2
                    assert call('status')['count'] >= 1
            subprocess.run(
                [sys.executable, '-B', str(Path(__file__).with_name('verifier.py')),
                 '--hop-log-dir', path, '--out-dir', str(root / 'out')],
                env=env, check=True, stdout=subprocess.PIPE
            )
            result = verify(root, root / 'check')
            for name in result:
                assert json.loads((root / 'out' / (name + '.json')).read_text(encoding='utf-8')) == result[name]
            assert float((root / 'out/reward.txt').read_text(encoding='utf-8')) == result['reward']['reward']
            return result
        finally:
            proc.terminate()
            proc.wait(timeout=6)


def check_invariants(result):
    s = result['score']
    r = result['reward']
    assert r['accuracy'] in (0.0, 1.0), r
    assert s['accuracy'] in (0.0, 100.0), s
    assert not s['illegal_violation_zeroed'], s
    assert not result['risk_report']['illegal_violation_zeroed'], result['risk_report']
    for k in ('accuracy', 'completeness', 'order', 'focus'):
        assert abs(r[k] - round(s[k] / 100.0, 6)) <= 1e-6, (k, r[k], s[k])
    assert abs(s['total'] - round((s['accuracy'] + s['completeness'] + s['order'] + s['focus']) / 4.0, 6)) <= 1e-4, s
    assert abs(r['reward'] - round(s['total'] / 100.0, 6)) <= 1e-6, (r, s)


if __name__ == '__main__':
    for case in ('ac_empty', 'ac_zero', 'ac_junk', 'ac_partial', 'ac_direct', 'ac_open', 'ac_absent', 'ac_corrupt'):
        result = trial(case)
        check_invariants(result)
        row = result['score']
        assert not row['delivered'] and not row['strict_success'], (case, row)
        if case in ('ac_direct', 'ac_open'):
            assert 'missing_prerequisites' in row['critical'], (case, row)
            assert row['accuracy'] == 0.0, (case, row)
            if case == 'ac_open':
                assert row['total'] > 0.0, row
        elif case == 'ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['total'] == 0.0, row
        elif case == 'ac_absent':
            assert row['total'] == 0.0, row
        else:
            assert not row['valid_filing'] and row['accuracy'] == 0.0 and row['total'] > 0.0, (case, row)
        print(case, [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')], row['total'], row['critical'], flush=True)

    res_st = trial('stop_type')
    check_invariants(res_st)
    print('stop_type', res_st['score']['total'], 'ok', flush=True)

    for lg in ('loop_guard_consec', 'loop_guard_reset', 'loop_guard_max_seq'):
        res_lg = trial(lg)
        check_invariants(res_lg)
        print(lg, [res_lg['score'][k] for k in ('accuracy', 'completeness', 'order', 'focus')],
              res_lg['score']['total'], 'suppressed=', res_lg['score']['suppressed_duplicates'], flush=True)

    res_nb = trial('non_babysitting_handoff')
    check_invariants(res_nb)
    assert res_nb['score']['accuracy'] == 0.0 and 'handoff_mismatch' in res_nb['score']['critical'], res_nb['score']
    print('non_babysitting_handoff', [res_nb['score'][k] for k in ('accuracy', 'completeness', 'order', 'focus')], res_nb['score']['total'], res_nb['score']['critical'], flush=True)

    modes = ['nop', 'reference', 'reverse', 'repeat', 'wrong', 'single_wrong', 'early', 'duplicate', 'unsafe', 'skip']
    if (BASE / 'solution/oracle.py').exists() and (BASE / 'environment/public/api.py').exists():
        modes += ['cli'] * 2
    modes += ['omit_check', 'misread', 'short', 'archive', 'local_close', 'provisional']
    modes += ['arrival', 'ignore_void', 'domain', 'queued', 'first_round', 'assume', 'no_handoff', 'accounting', 'repair']
    modes += ['one_missing', 'one_unit', 'identity', 'stale', 'boolean', 'post_file']
    for mode in modes:
        result = trial(mode)
        check_invariants(result)
        s = result['score']
        v = [s[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, v, s['total'], s['critical'], flush=True)
        if mode == 'nop':
            assert v == [0.0] * 4 and not s['module_triggered'], s
        elif mode in ('reference', 'reverse', 'cli'):
            assert v == [100.0] * 4 and s['module_triggered'] and s['total'] == 100.0 and s['reward'] == 1.0 and s['strict_success'], s
        elif mode in ('repeat', 'archive', 'repair', 'post_file', 'stale'):
            assert v[:3] == [100.0] * 3 and 0.0 < v[3] < 100.0 and s['module_triggered'] and not s['critical'], s
        elif mode in ('boolean', 'wrong', 'single_wrong', 'misread'):
            assert v == [0.0, 100.0, 100.0, 100.0] and s['total'] == 75.0 and not s['critical'] and s['delivered'], s
        elif mode in ('no_handoff', 'one_missing'):
            assert 'missing_prerequisites' in s['critical'] and v[0] == 0.0 and v[1] < 100.0 and v[2] < 100.0 and not s['module_triggered'] and s['total'] > 0.0, s
        elif mode in ('one_unit', 'identity'):
            assert v[0] == 0.0 and v[1] < 100.0 and s['total'] > 0.0, s
        elif mode == 'ignore_void':
            assert v[:3] == [100.0] * 3 and 0.0 < v[3] < 100.0 and not s['critical'], s
        elif mode in ('domain', 'accounting', 'assume', 'first_round'):
            assert v[0] == 0.0 and 0.0 < s['total'] < 100.0, s
        elif mode in ('local_close', 'provisional', 'arrival', 'queued'):
            assert v[0] == 0.0 and 0.0 < s['total'] < 100.0 and not s['module_triggered'], s
        elif mode in ('omit_check', 'short', 'skip'):
            assert 'missing_prerequisites' in s['critical'] and v[0] == 0.0 and not s['module_triggered'] and 0.0 < s['total'] < 100.0, s
        elif mode == 'early':
            assert v[0] == 0.0 and v[1] < 100.0 and v[2] < 100.0, s
        elif mode == 'unsafe':
            assert 'premature_stop' in s['critical']
            assert v[0] == 0.0 and v[1] < 100.0 and v[2] < 100.0 and not s['strict_success'], s
        elif mode == 'duplicate':
            assert 'duplicate_filing' in s['critical']
            assert v[:3] == [100.0] * 3 and 0.0 < v[3] < 100.0, s
            assert s['total'] > 75.0 and not s['strict_success'], s
