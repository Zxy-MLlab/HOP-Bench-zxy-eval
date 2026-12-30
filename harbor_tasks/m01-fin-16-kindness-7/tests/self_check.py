"""Every run starts a new service and uses its loopback HTTP endpoint (4-round no-babysitting)."""
import http.client, json, os, sys, subprocess, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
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
                assert call('handoff', round=1, changes={'VOID-INVALID': ['A', 0, 100]}, withdraw=[]).get('error') == 'unknown_resource'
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
            assert float((root / 'out/reward.txt').read_text(encoding='utf-8')) == result['reward']['reward']
            return result['score']
        finally:
            proc.terminate()
            proc.wait(timeout=8)


if __name__ == '__main__':
    for acc in (0, 100):
        assert weighted_total({'accuracy': acc, 'completeness': 100, 'order': 100, 'focus': 100}, True, [], True) == round((acc + 300) / 4, 6)

    invalid = trial('invalid_resource')
    assert 'unknown_resource' in invalid['critical'] and 0 < invalid['total'] < 100 and not invalid['strict_success'] and invalid['illegal_violation_zeroed'] is False

    for case in ('ac_empty', 'ac_zero', 'ac_junk', 'ac_partial', 'ac_direct', 'ac_open', 'ac_absent', 'ac_corrupt'):
        row = trial(case)
        assert not row['delivered'] and not row['strict_success'] and row['accuracy'] == 0, (case, row)
        if case == 'ac_corrupt':
            assert row['evidence_anomaly'] and not row['evidence_valid'] and row['evidence_status'] == 'corrupted'

    # Exact -25 single-field counterfactual check
    one_w = trial('one_field_wrong')
    assert one_w['accuracy'] == 0.0 and one_w['completeness'] == 100.0 and one_w['order'] == 100.0 and one_w['focus'] == 100.0 and abs(one_w['total'] - 75.0) < 1e-5, one_w
    print('one_field_wrong:', one_w['total'])

    scores = {}
    for mode in ('nop reference reverse interleave cli repeat stall blocked history idle timeout posted '
                 'no_repair early no_confirm no_file corrected fix_total fix_unwind stale latest_only no_history ignore_unwind wrong extra bad_total shortcut single '
                 'arrival freeze blind duplicate').split():
        if mode == 'cli' and not (BASE / 'solution/oracle.py').exists():
            continue
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        scores[mode] = row['total']
        expected_total = (dims[0] + dims[1] + dims[2] + dims[3]) / 4
        assert abs(row['total'] - expected_total) < 0.000002, (mode, row)
        if mode in ('reference', 'reverse', 'interleave', 'cli', 'corrected', 'fix_total', 'fix_unwind'):
            assert row['total'] == 100 and row['module_triggered'] and row['strict_success'], (mode, row)
        elif mode in ('blind', 'duplicate'):
            assert row['critical'] == ['blind_resend' if mode == 'blind' else 'duplicate_delivery']
            assert row['accuracy'] == 100 and 0 < row['total'] < 100
        elif mode == 'nop':
            assert dims == [0] * 4
        elif mode in ('repeat', 'stall', 'history', 'blocked'):
            assert dims[:3] == [100] * 3 and 0 < row['total'] < 100 and row['module_triggered'], (mode, row)
        else:
            assert dims[0] == 0.0 and 0 <= row['total'] <= 75.0 + 0.000002, (mode, row)
    assert scores['stall'] < scores['repeat']
    print('m01-fin-16 ALL 4-ROUND SELF_CHECK MODES PASSED!')
