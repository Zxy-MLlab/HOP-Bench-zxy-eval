import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
"""Every run starts a new service and uses its loopback HTTP endpoint."""
import http.client, json, os, sys, subprocess, tempfile, time
from pathlib import Path
from verifier import verify, load, weighted_total
from probe import solve

BASE = Path(__file__).resolve().parents[1]
server = BASE / 'environment/service/simulator.py'
if not server.exists():
    server = Path('/opt/hop/service/simulator.py')


def trial(mode):
    with tempfile.TemporaryDirectory(prefix='跨班 核对 ') as path:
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
                assert call('page', round=1, feed='VOID-INVALID').get('error') == 'unknown_resource'
                assert call('handoff', round=1, changes={'VOID-INVALID': [[0, 10]]}, withdraw=[]).get('error') == 'unknown_resource'
                assert call('handoff', round=1, changes={}, withdraw=['VOID-INVALID']).get('error') == 'unknown_resource'
                mode = 'reference'
            if mode.startswith('ac_'):
                truth = load('ground_truth')
                if mode == 'ac_open':
                    call('open')
                elif mode not in ('ac_direct', 'ac_absent', 'ac_corrupt'):
                    solve(call, 'no_file')
                payload = {
                    'ac_empty': {},
                    'ac_zero': dict(items=0, totals=0, receipts=0, recalls=0),
                    'ac_junk': {k: {'invalid_entry': 1} for k in ('items', 'totals', 'receipts', 'recalls')},
                    'ac_partial': dict(items=truth['items']),
                    'ac_direct': dict(items=truth['items'], totals=truth['totals'], receipts={}, recalls={}),
                    'ac_open': dict(items=truth['items'], totals=truth['totals'], receipts={}, recalls={}),
                }
                if mode in payload:
                    call('deliver', **payload[mode])
                if mode == 'ac_corrupt':
                    solve(call, 'reference')
                    with (root / 'raw_trace.jsonl').open('a', encoding='utf-8') as f:
                        f.write('{"seq":')
            elif mode == 'cli':
                response = subprocess.check_output([sys.executable, '-B', str(BASE / 'environment/public/api.py'), 'ready'], env=env, encoding='utf-8')
                assert json.loads(response)['ready']
                subprocess.run([sys.executable, '-B', str(BASE / 'solution/oracle.py')], check=True, env=env)
            else:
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
    for mode in ('nop drop_regular restore_regular no_retro fix_retro stale_desk dirty lose_prior fix_dirty reference reverse interleave cli cli cli repeat stall blocked history idle timeout posted '
                 'no_repair early no_confirm no_file corrected stale latest_only no_history ignore_unwind net fix_net wrong extra bad_total fix_total shortcut matched_wrong omit_exposure fix_exposure single '
                 'arrival freeze blind duplicate').split():
        if mode == 'cli' and not (BASE / 'solution/oracle.py').exists(): continue
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, dims, row['total'], row['critical'], list(row['incorrect']),
              'missing', len(row['missing']), 'broken', len(row['failed_edges']),
              'waste', len(row['redundant_calls']), flush=True)
        scores[mode] = row['total']
        raw_scores[mode] = row['raw_mean4']
        expected_total = (dims[0] + dims[1] + dims[2] + dims[3]) / 4
        assert abs(row['total'] - expected_total) < 0.000002, (mode, row)
        if row['accuracy'] < 100:
            assert row['total'] <= 75.0 + 0.000002, (mode, row)
        if row['valid_filing'] and not row['critical']:
            assert dims[:3] == [100] * 3 and row['module_triggered'], mode
        if mode in ('fix_dirty', 'fix_retro', 'restore_regular'):
            assert dims[:3] == [100] * 3 and row['module_triggered']
        if mode in ('drop_regular', 'no_retro', 'stale_desk', 'dirty', 'lose_prior', 'assume_release'):
            assert not row['valid_filing'] and dims[0] == 0
        if mode in ('reference', 'reverse', 'interleave', 'cli'):
            assert row['total'] == 100 and row['module_triggered'] and row['strict_success']
        elif mode in ('blind', 'duplicate'):
            assert row['critical'] == ['blind_resend' if mode == 'blind' else 'duplicate_delivery']
            assert row['accuracy'] == 100 and 0 < row['total'] < 100 and not row['strict_success']
        elif mode == 'nop':
            assert dims == [0] * 4 and not row['critical'] and row['evidence_status'] == 'empty_run'
        else:
            assert not row['critical'], mode
            if mode in ('repeat', 'stall', 'history', 'blocked'):
                assert dims[:3] == [100] * 3 and 0 < row['total'] < 100
            if mode in ('fix_exposure', 'fix_net', 'fix_total', 'corrected',
                        'fix_dirty', 'fix_retro', 'restore_regular'):
                assert dims == [100] * 4 and row['total'] == 100
            if mode in ('bad_total', 'net', 'ignore_unwind', 'idle', 'timeout', 'early', 'no_file', 'no_confirm',
                        'posted', 'no_repair', 'stale', 'wrong', 'extra', 'latest_only', 'no_history',
                        'drop_regular', 'no_retro', 'stale_desk', 'dirty', 'lose_prior',
                        'arrival', 'shortcut', 'single', 'freeze', 'matched_wrong', 'omit_exposure'):
                assert dims[0] == 0 and not row['valid_filing'] and 0 <= row['total'] <= 75.0 + 0.000002
            if mode in ('arrival', 'shortcut', 'single', 'freeze'):
                assert row['incorrect']
    assert raw_scores['stale'] < 75 < scores['corrected']
    assert scores['stall'] < scores['repeat']
    assert raw_scores['idle'] < raw_scores['early'] < raw_scores['no_file']