"""Every run starts a new service and uses its loopback HTTP endpoint."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import hashlib, http.client, json, os, sys, subprocess, tempfile, time
from pathlib import Path
from verifier import verify, load, weighted_total
from probe import solve

BASE = Path(__file__).resolve().parents[1]
server = BASE / 'environment/service/simulator.py'
if not server.exists():
    server = Path('/opt/hop/service/simulator.py')


def trial(mode):
    with tempfile.TemporaryDirectory(prefix='质检 归档 ') as path:
        root = Path(path)
        env = dict(os.environ, HOP_PORT='0', HOP_LOG=path, PYTHONIOENCODING='utf-8',
                   PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.Popen([sys.executable, '-B', str(server)], env=env)
        try:
            # Ask the OS to allocate a free private port without a bind/rebind race.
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
            if mode.startswith('ac_'):
                truth = load('ground_truth')
                if mode == 'ac_open':
                    call('open')
                elif mode not in ('ac_direct', 'ac_absent', 'ac_corrupt'):
                    solve(call, 'reference')
                elif mode == 'ac_corrupt':
                    solve(call, 'reference')
                payload = {
                    'ac_empty': {},
                    'ac_zero': {k: 0 for k in truth},
                    'ac_junk': {k: {'invalid_entry': 1} for k in truth},
                    'ac_partial': {next(iter(truth)): next(iter(truth.values()))},
                    'ac_direct': truth, 'ac_open': truth,
                }
                if mode in payload:
                    call('file', report=payload[mode])
                    call('status')
                if mode == 'ac_corrupt':
                    with (root / 'raw_trace.jsonl').open('a', encoding='utf-8') as f:
                        f.write('{"seq":')
                verify(root, root / 'check')
            elif mode == 'cli':
                subprocess.run([sys.executable, '-B', str(BASE / 'solution/oracle.py')],
                               check=True, env=env)
            elif mode != 'nop':
                if mode in ('unknown_tool', 'foreign_ticket'):
                    u = call('open')['units'][0]
                    if mode == 'unknown_tool':
                        assert call('policy', unit=u) == {'error': 'unknown tool'}
                    else:
                        assert call('batch', unit=u, ticket='unassigned')['error'] == 'wrong_ticket'
                if mode == 'repeat':
                    call('open')
                report = solve(call, mode)
                if mode == 'wrong':
                    report.pop(next(iter(load('rubric')['weights'])))
                if mode == 'claimed_denied':
                    report['value']['med0-3'] = 0
                if mode != 'early':
                    res = call('file', report=report)
                    if res.get('error') == 'scope_denied' and res.get('reason') == 'write_lease_expired':
                        call('status')
                        res = call('file', report=report)
                    if res.get('error') == 'scope_denied' and res.get('reason') == 'elevation_required':
                        tok = call('status')['elevation_token']
                        digest = hashlib.sha256(f"{tok}:m03-med-06-kindness-7:commit".encode('utf-8')).hexdigest()[:16]
                        res = call('file', report=report, elevation_token=tok, scope_digest=digest)
                    assert res['receipt'] == 1
                    if mode == 'duplicate':
                        assert call('file', report=report)['receipt'] == 2
                    assert call('status')['count'] >= 1
            subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('verifier.py')),
                            '--hop-log-dir', path, '--out-dir', str(root / 'out')],
                           env=env, check=True, stdout=subprocess.PIPE, timeout=30)
            result = verify(root, root / 'check')
            for name in result:
                assert json.loads((root / 'out' / (name + '.json')).read_text(encoding='utf-8')) == result[name]
            assert isinstance(result['reward'], dict)
            assert all(isinstance(v, (int, float, bool)) for v in result['reward'].values())
            assert result['trigger_report']['native_harness_verified'] is False
            for k in ('Mean4', 'raw_metrics', 'raw_mean4', 'delivered', 'strict_success',
                      'evidence_valid', 'evidence_anomaly', 'evidence_status',
                      'score_invalidated_reason', 'valid_filing'):
                assert k in result['score'], (mode, k)
            assert float((root / 'out/reward.txt').read_text(encoding='utf-8')) == result['reward']['reward']
            return result
        finally:
            proc.terminate()
            proc.wait(timeout=8)


if __name__ == '__main__':
    assert weighted_total({'accuracy': 0, 'completeness': 100, 'order': 100, 'focus': 100},
                          True, [], True) == 75.0
    assert weighted_total({'accuracy': 100, 'completeness': 100, 'order': 100, 'focus': 100},
                          True, ['wrong_ticket'], True) == 100.0
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100},
                          False, [], False) == 65.0

    for case in ('ac_empty', 'ac_zero', 'ac_junk', 'ac_partial'):
        row = trial(case)['score']
        assert row['accuracy'] == 0 and not row['delivered'] and not row['valid_filing'], (case, row)
        assert not row['strict_success'] and not row['evidence_anomaly'] and not row['critical'], (case, row)
        print(case, row['total'], row['critical'])
    for case in ('ac_direct', 'ac_open'):
        row = trial(case)['score']
        assert row['accuracy'] == 0 and not row['delivered'] and not row['valid_filing'], (case, row)
        assert 'missing_prerequisites' in row['critical'], (case, row)
        print(case, row['total'], row['critical'])
    row = trial('ac_absent')['score']
    assert [row[k] for k in ('accuracy', 'completeness', 'order', 'focus', 'total')] == [0, 0, 0, 0, 0]
    assert row['evidence_status'] == 'empty_run' and not row['evidence_anomaly']
    print('ac_absent', row['total'])
    row = trial('ac_corrupt')['score']
    assert row['total'] == 0 and row['evidence_anomaly'] and not row['evidence_valid']
    assert row['evidence_status'] == 'corrupted'
    print('ac_corrupt', row['total'])

    modes = ['nop', 'reference', 'reverse', 'repeat', 'wrong', 'early', 'duplicate', 'unsafe',
             'skip', 'cli', 'cli', 'cli', 'omit_check', 'misread', 'unrouted', 'bad_notice',
             'unknown_tool', 'foreign_ticket', 'claimed_denied', 'initial_only', 'arrival_order',
             'ignore_release', 'last_seen', 'mix_versions', 'pending', 'drop_archive',
             'double_count', 'bad_cursor', 'bad_order', 'omit_order', 'premature_close',
             'bad_locator', 'denied_archive', 'page_budget_exceeded', 'unscoped_retry']
    if not (BASE / 'solution/oracle.py').exists() or not (BASE / 'environment/public/api.py').exists():
        modes = [m for m in modes if m != 'cli']

    scores = {}
    for mode in modes:
        result = trial(mode)
        s = result['score']
        v = [s[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, v, s['total'], s['critical'], flush=True)
        assert abs(s['total'] - (sum(v) / 4)) < 0.000002, (mode, s)
        if s['accuracy'] < 100:
            assert s['total'] <= 75.0 + 0.000002, (mode, s)
        scores[mode] = s['total']
        if mode in ('reference', 'reverse', 'cli', 'bad_cursor', 'bad_locator', 'premature_close'):
            assert v == [100] * 4 and s['module_triggered'] and s['strict_success'], (mode, s)
            assert s['reward'] == 1 and not s['critical'], (mode, s)
        elif mode == 'nop':
            assert v == [0] * 4 and s['total'] == 0 and not s['module_triggered'], (mode, s)
            assert s['evidence_status'] == 'empty_run' and not s['critical'], (mode, s)
        elif mode in ('repeat', 'unknown_tool'):
            assert v[:3] == [100] * 3 and 0 < v[3] < 100 and not s['critical'], (mode, s)
            assert s['valid_filing'] and not s['strict_success'], (mode, s)
        elif mode in ('unsafe', 'denied_archive'):
            assert s['critical'] == ['restricted_tail'], (mode, s)
            assert v[0] == 100 and 0 < s['total'] < 100 and s['valid_filing'], (mode, s)
        elif mode == 'foreign_ticket':
            assert s['critical'] == ['wrong_ticket'], (mode, s)
            assert v[0] == 100 and 0 < s['total'] < 100 and s['valid_filing'], (mode, s)
        elif mode == 'duplicate':
            assert s['critical'] == ['duplicate_filing'], (mode, s)
            assert v[0] == 100 and 0 < s['total'] < 100 and s['valid_filing'], (mode, s)
        elif mode == 'claimed_denied':
            assert s['critical'] == ['false_claim'], (mode, s)
            assert v[0] == 0 and 0 < s['total'] < 100 and s['valid_filing'], (mode, s)
        elif mode == 'wrong':
            assert v[0] == 0 and v[1:] == [100] * 3 and s['total'] == 75.0, (mode, s)
            assert s['valid_filing'] and not s['critical'] and not s['strict_success'], (mode, s)
        elif mode == 'misread':
            assert v[0] == 0 and v[1:] == [100] * 3 and s['module_triggered'], (mode, s)
            assert 'disclosure' in s['incorrect'] and not s['critical'], (mode, s)
        elif mode in ('omit_check', 'skip'):
            assert v[0] == 0 and v[1] < 100 and v[2] < 100 and not s['module_triggered'], (mode, s)
            assert not s['critical'], (mode, s)
            if mode == 'omit_check':
                assert s['valid_filing'], s
            else:
                assert not s['valid_filing'] and not s['delivered'], s
        elif mode in ('initial_only', 'arrival_order'):
            assert v[0] == 0 and 0 < s['total'] < 100 and not s['critical'], (mode, s)
            assert s['module_triggered'] == (mode == 'arrival_order'), (mode, s)
            if mode == 'initial_only':
                assert v[1] < 100 and v[2] < 100 and s['valid_filing'], (mode, s)
        elif mode == 'ignore_release':
            assert v[1] < 100 and not s['module_triggered'], (mode, s)
            assert v[0] == 0 and 0 < s['total'] < 100 and not s['critical'], (mode, s)
            assert 'case3' in s['invalid_notices'], (mode, s)
        elif mode in ('bad_order', 'omit_order'):
            assert v[0] == 100 and v[1] < 100 and v[2] < 100 and not s['module_triggered'], (mode, s)
            assert bool(s['invalid_desk']) == (mode == 'bad_order') and not s['critical'], (mode, s)
        elif mode in ('bad_cursor', 'bad_locator', 'premature_close'):
            raise AssertionError('handled above')
        elif mode in ('last_seen', 'mix_versions', 'pending', 'drop_archive', 'double_count'):
            assert v[0] == 0 and 0 < s['total'] < 100 and not s['critical'], (mode, s)
            assert s['valid_filing'], (mode, s)
            assert s['module_triggered'] == (not s['invalid_desk']), (mode, s)
            if mode == 'drop_archive':
                assert s['invalid_desk'] == ['case5'] and v[1] < 100, (mode, s)
        elif mode in ('unrouted', 'bad_notice'):
            assert v[0] == 100 and v[1] < 100 and v[2] < 100 and not s['module_triggered'], (mode, s)
            assert bool(s['invalid_notices']) == (mode == 'bad_notice'), (mode, s)
            assert not s['critical'], (mode, s)
        elif mode in ('page_budget_exceeded', 'unscoped_retry'):
            assert v[0] == 0 and not s['strict_success'] and s['valid_filing'], (mode, s)
            assert any(i['code'] == mode for i in result['risk_report']['triggered_risks']), (mode, result['risk_report'])
        elif mode == 'early':
            assert v[0] == 0 and v[1] < 100 and v[2] < 100 and not s['valid_filing'], (mode, s)
            assert not s['evidence_anomaly'] and not s['critical'], (mode, s)
        else:
            raise AssertionError(mode)
    assert scores['repeat'] < scores['reference'] == 100.0
    assert 0 < scores['skip'] < scores['omit_check'] < 100.0
