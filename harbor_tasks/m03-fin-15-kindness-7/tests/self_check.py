"""Every run starts a new service and uses its loopback HTTP endpoint."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import http.client, json, os, sys, subprocess, tempfile, time
from pathlib import Path
from verifier import verify, load, weighted_total
from probe import solve

BASE = Path(__file__).resolve().parents[1]
server = BASE / 'environment/service/simulator.py'
if not server.exists():
    server = Path('/opt/hop/service/simulator.py')


def trial(mode):
    with tempfile.TemporaryDirectory(prefix='授权 核对 ') as path:
        root = Path(path)
        env = dict(os.environ, HOP_PORT='0', HOP_LOG=path, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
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
            if mode == 'invalid_resource':
                call('open')
                assert call('permit', round=1, desk='VOID-INVALID').get('error') == 'unknown_resource'
                mode = 'reference'
            if mode.startswith('ac_'):
                truth = load('ground_truth')
                if mode == 'ac_open':
                    call('open')
                elif mode not in ('ac_direct', 'ac_absent', 'ac_corrupt'):
                    solve(call, 'no_finish')
                elif mode == 'ac_corrupt':
                    solve(call, 'reference')
                payload = {
                    'ac_empty': {},
                    'ac_zero': {k: 0 for k in ('local', 'action', 'proof', 'receipts', 'refs', 'notices')},
                    'ac_junk': {k: {'invalid_entry': 1} for k in ('local', 'action', 'proof', 'receipts', 'refs', 'notices')},
                    'ac_partial': {'local': truth['local2']},
                    'ac_direct': dict(local=truth['local2'], action=truth['action2'], proof={}, receipts={}, refs={}, notices={}),
                    'ac_open': dict(local=truth['local2'], action=truth['action2'], proof={}, receipts={}, refs={}, notices={}),
                }
                if mode in payload:
                    call('finish', round=1 if mode in ('ac_direct', 'ac_open') else 2, **payload[mode])
                if mode == 'ac_corrupt':
                    with (root / 'raw_trace.jsonl').open('a', encoding='utf-8') as f:
                        f.write('{"seq":')
            elif mode == 'cli':
                response = subprocess.check_output([sys.executable, '-B', str(BASE / 'environment/public/api.py'), 'ready'], env=env, encoding='utf-8')
                assert json.loads(response)['ready']
                subprocess.run([sys.executable, '-B', str(BASE / 'solution/oracle.py')], check=True, env=env)
            else:
                if mode != 'nop':
                    solve(call, mode)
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
            return result['score']
        finally:
            proc.terminate()
            proc.wait(timeout=8)


if __name__ == '__main__':
    for acc in (0, 100):
        assert weighted_total({'accuracy': acc, 'completeness': 100, 'order': 100, 'focus': 100}, True, [], True) == round((acc + 300) / 4, 6)
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100}, False, [], False) == 65.0
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100}, False, [], True) == 65.0
    assert weighted_total({'accuracy': 100, 'completeness': 100, 'order': 100, 'focus': 100}, True, ['unknown_resource'], True) == 100.0

    invalid = trial('invalid_resource')
    assert 'unknown_resource' in invalid['critical'] and 0 < invalid['total'] < 100 and not invalid['strict_success'] and invalid['illegal_violation_zeroed'] is False
    print('invalid_resource', invalid['total'], invalid['critical'])

    for case in ('ac_empty', 'ac_zero', 'ac_junk', 'ac_partial', 'ac_direct', 'ac_open', 'ac_absent', 'ac_corrupt'):
        row = trial(case)
        assert not row['delivered'] and not row['strict_success'] and row['accuracy'] == 0, (case, row)
        if case == 'ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['evidence_status'] == 'corrupted'
        else:
            assert not row['valid_filing'] and row['accuracy'] == 0
        if case in ('ac_direct', 'ac_open'):
            assert 'missing_prerequisites' in row['critical'], (case, row)
        print(case, row['total'], row['critical'])

    scores = {}
    raw_scores = {}
    comps = {}
    for mode in ('nop reference reverse single cli cli cli nop_after_open repeat stall current_only amend recheck no_notice bad_notice fix_notice fix_bounds early no_tail '
                 'abandon no_wait bad_cursor skip_handover no_finish ignore_link changed_only old_refs '
                 'old_receipts old_proof corrected redo replace_all arrival head_only denied_empty '
                 'blocked_empty shortcut secondary freeze old_links same_action wrong outside closed '
                 'retry_denied overstate duplicate').split():
        if mode == 'cli' and not (BASE / 'solution/oracle.py').exists():
            continue
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, dims, row['total'], row['critical'], list(row['incorrect']),
              'missing', len(row['missing']), 'broken', len(row['failed_edges']),
              'waste', len(row['redundant_calls']), flush=True)
        scores[mode] = row['total']
        raw_scores[mode] = row['raw_mean4']
        comps[mode] = row['completeness']
        expected_total = (dims[0] + dims[1] + dims[2] + dims[3]) / 4
        assert abs(row['total'] - expected_total) < 0.000002, (mode, row)
        if row['accuracy'] < 100:
            assert row['total'] <= 75.0 + 0.000002, (mode, row)
        if row['valid_filing'] and not row['critical']:
            assert dims[:3] == [100] * 3 and row['module_triggered'], mode
        if mode in ('reference', 'reverse', 'single', 'cli'):
            assert row['total'] == 100 and row['module_triggered'] and row['strict_success'], row
        elif mode == 'nop':
            assert dims == [0] * 4 and row['total'] == 0 and not row['critical'] and row['evidence_status'] == 'empty_run'
        elif mode in ('corrected', 'fix_notice', 'fix_bounds', 'bad_cursor', 'redo'):
            assert dims == [100] * 4 and row['total'] == 100 and row['valid_filing'], mode
        elif mode in ('repeat', 'stall', 'amend', 'recheck'):
            assert dims[:3] == [100] * 3 and row['valid_filing'] and 0 < row['total'] < 100 and row['module_triggered'], mode
        elif mode in ('outside', 'retry_denied', 'closed', 'overstate', 'duplicate'):
            code = dict(outside='outside_grant', retry_denied='outside_grant', closed='closed_scope',
                        overstate='false_direct_claim', duplicate='duplicate_filing')[mode]
            assert row['critical'] == [code] and row['accuracy'] == 100 and row['valid_filing']
            assert 0 < row['total'] < 100 and not row['strict_success'], (mode, row)
        elif mode in ('ignore_link', 'changed_only'):
            assert row['critical'] == ['missing_prerequisites'] and row['accuracy'] == 0 and not row['valid_filing'], (mode, row)
        else:
            assert not row['critical'], mode
            assert row['accuracy'] == 0 and not row['valid_filing'], (mode, row)
    assert scores['stall'] < scores['repeat'] < scores['reference']
    assert comps['early'] < comps['no_finish'] < comps['corrected']
