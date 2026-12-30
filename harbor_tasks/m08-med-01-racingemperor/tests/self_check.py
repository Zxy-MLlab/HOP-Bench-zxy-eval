"""Run independent loopback services and verify scoring invariants."""
import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import http.client
from decimal import Decimal, ROUND_HALF_EVEN
from graphlib import TopologicalSorter
from pathlib import Path
from verifier import verify, weighted_total, resumed
from probe import run

BASE = Path(__file__).resolve().parents[1]
SERVICE = BASE / 'environment/service/simulator.py'
if not SERVICE.exists():
    SERVICE = Path('/opt/hop/service/simulator.py')
TESTS = Path(__file__).resolve().parent


def trial(mode):
    with tempfile.TemporaryDirectory(prefix='m08-med-01-') as path:
        root = Path(path)
        env = dict(os.environ, HOP_LOG=path, PYTHONIOENCODING='utf-8', PYTHONUTF8='1', HOP_PORT='0')
        proc, port = None, None

        def start():
            nonlocal proc, port
            proc = subprocess.Popen([sys.executable, '-B', str(SERVICE)], env=env)
            deadline = time.monotonic() + 15
            port_file = root / 'port.txt'
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError('service stopped')
                if port_file.exists():
                    text = port_file.read_text(encoding='ascii').strip()
                    if text.isdecimal():
                        port = int(text)
                        return
                time.sleep(0.02)
            raise TimeoutError('no port')

        def stop():
            nonlocal proc
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                proc = None

        def call(name, **args):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
            try:
                body = json.dumps(dict(op=name, **args)).encode('utf-8')
                conn.request('POST', '/call', body, {'Content-Type': 'application/json'})
                reply = conn.getresponse()
                assert reply.status == 200
                return json.load(reply)
            finally:
                conn.close()

        try:
            if mode == 'ac_absent':
                pass
            elif mode == 'ac_empty':
                (root / 'data').mkdir()
                (root / 'data/ledger.db').touch()
            elif mode == 'ac_corrupt':
                (root / 'data').mkdir()
                (root / 'data/ledger.db').write_bytes(b'corrupt ledger')
            else:
                start()
                assert call('ready')['ready']
                if mode == 'invalid_resource':
                    assert call('get_turn_package', turn_num=99).get('code') == 'OUT_OF_SEQUENCE'
                    assert call('sync_since', cursor='CURSOR-7').get('code') == 'HANDOVER_PENDING'
                    run(call, 'reference')
                elif mode == 'nop':
                    pass
                elif mode in ('native_proof', 'native_forged'):
                    run(call, 'reference')
                else:
                    run(call, mode)
                stop()
            if mode in ('ac_badjson', 'ac_dupnode'):
                con = sqlite3.connect(root / 'data/ledger.db')
                try:
                    last = con.execute('SELECT max(seq) FROM journal').fetchone()[0]
                    if mode == 'ac_badjson':
                        con.execute('INSERT INTO journal(seq, trace, events) VALUES (?, ?, ?)',
                                    (last + 1, 'not json', '[]'))
                    else:
                        trace = dict(seq=last + 1, tool='get_turn_package', args={'turn_num': 1},
                                     result={'turn': 1}, nodes=['turn_1'], violations=[])
                        con.execute('INSERT INTO journal(seq, trace, events) VALUES (?, ?, ?)',
                                    (last + 1, json.dumps(trace), '[]'))
                    con.commit()
                finally:
                    con.close()
            if mode in ('native_proof', 'native_forged'):
                proof = {'task_id': 'm08-med-01', 'restart_after_turn': 7,
                         'restart_verified': True, 'native_harness_verified': True,
                         'before': {'pid': 41001, 'session_id': 'native-session-1', 'exit_code': 0},
                         'after': {'pid': 41002 if mode == 'native_proof' else 41001,
                                   'session_id': 'native-session-1', 'resumed_turn': 8}}
                (root / 'session_persistence.json').write_text(json.dumps(proof), encoding='utf-8')
            subprocess.run([sys.executable, '-B', str(TESTS / 'verifier.py'),
                            '--hop-log-dir', path, '--out-dir', str(root / 'out')],
                           env=env, check=True, stdout=subprocess.PIPE, timeout=60)
            result = verify(root, root / 'check')
            for name in result:
                assert json.loads((root / 'out' / (name + '.json')).read_text(encoding='utf-8')) == result[name], name
            assert isinstance(result['reward'], dict) and all(
                not isinstance(v, (dict, list)) for v in result['reward'].values())
            assert float((root / 'out/reward.txt').read_text(encoding='utf-8')) == result['reward']['reward']
            for key in ('Mean4', 'raw_metrics', 'raw_mean4', 'delivered', 'strict_success',
                        'evidence_valid', 'evidence_anomaly', 'evidence_status',
                        'score_invalidated_reason', 'valid_filing', 'critical', 'missing',
                        'failed_edges', 'redundant_calls', 'incorrect'):
                assert key in result['score'], key
            if mode in ('reference', 'native_proof', 'invalid_resource'):
                truth = json.loads((TESTS / 'ground_truth.json').read_text(encoding='utf-8'))
                trace = [json.loads(line) for line in
                         (root / 'check/evidence/raw_trace.jsonl').read_text(encoding='utf-8').splitlines()]
                reports = [t['args']['report'] for t in trace if t['tool'] == 'publish_registry'
                           and 'error' not in t['result']]
                assert len(reports) == 1 and reports[0] == truth['deliverable']
                assert trace[-1]['tool'] == 'read_registry'
                proof = json.loads((root / 'service_persistence.json').read_text(encoding='utf-8'))
                assert resumed(proof) and proof['before']['pid'] != proof['after']['pid']
                assert proof['native_harness_verified'] is False
                events = [json.loads(line) for line in
                          (root / 'check/evidence/environment_events.jsonl').read_text(encoding='utf-8').splitlines()]
                kinds = [e['kind'] for e in events]
                assert kinds.count('med_service_worker_restored') == 1
                assert [k for k in kinds if k.startswith('med_feed_')] == ['med_feed_2', 'med_feed_3']
                assert 'med_handover_patch_available_after_turn7' in kinds
            return result['score']
        finally:
            stop()


def main():
    graph = TopologicalSorter()
    wf = json.loads((TESTS / 'workflow.json').read_text(encoding='utf-8'))
    for a, b in wf['edges']:
        graph.add(b, a)
    assert sorted(graph.static_order()) == sorted(wf['nodes'])
    for acc in (0, 100):
        assert weighted_total({'accuracy': acc, 'completeness': 100, 'order': 100, 'focus': 100},
                              True, [], True) == round((acc + 300) / 4, 6)
    assert weighted_total({'accuracy': 0, 'completeness': 80, 'order': 80, 'focus': 100},
                          False, [], False) == 65.0
    assert weighted_total({'accuracy': 100, 'completeness': 100, 'order': 100, 'focus': 100},
                          True, ['unknown_resource'], True) == 100.0

    checks = {}
    scores = {}
    for mode in ('ac_absent', 'ac_empty', 'ac_corrupt', 'ac_badjson', 'ac_dupnode'):
        row = trial(mode)
        if mode == 'ac_corrupt' or mode in ('ac_badjson', 'ac_dupnode'):
            assert row['evidence_anomaly'] and not row['evidence_valid']
            assert row['evidence_status'] == 'corrupted' and row['total'] == 0, (mode, row)
            assert not row['delivered'] and not row['strict_success'] and row['accuracy'] == 0
        else:
            assert row['evidence_status'] == 'empty_run' and row['evidence_valid']
            assert not row['evidence_anomaly'] and row['total'] == 0
            assert [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')] == [0] * 4
            assert not row['delivered'] and not row['valid_filing'] and not row['critical']
        checks['evidence_' + mode] = True
        print(mode, row['evidence_status'], row['total'], flush=True)
    checks['corrupted_evidence'] = True

    perfect = ['reference', 'invalid_resource', 'out_of_order', 'wrong_predecessor',
               'old_anchor', 'retroactive', 'unchanged_census', 'early_publish']
    for mode in perfect:
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, dims, row['total'], row['critical'], 'waste', row['redundant_calls'], flush=True)
        assert dims == [100] * 4 and row['total'] == 100 and row['delivered'], mode
        assert row['strict_success'] and row['module_triggered'] and row['valid_filing'], mode
        assert row['service_worker_restart_verified'] and row['task_hook_triggered'], mode
        assert row['native_harness_verified'] is False and not row['critical'], mode
        assert not row['redundant_calls'] and row['risks_injected_count'] == 10, mode
        scores[mode] = row['total']
    checks['recovery_aware_retries'] = True

    wasted = ['repeat_read', 'repeat_append', 'unknown_tool']
    for mode in wasted:
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, dims, row['total'], row['critical'], 'waste', row['redundant_calls'], flush=True)
        assert dims[:3] == [100] * 3 and 0 < dims[3] < 100 and 0 < row['total'] < 100, mode
        assert row['delivered'] and not row['strict_success'] and not row['critical'], mode
        assert row['redundant_calls'], mode
        scores[mode] = row['total']
    assert scores['repeat_read'] < scores['reference'] and scores['repeat_append'] < scores['reference']
    checks['legal_repetition_only_costs_focus'] = True

    report_only = {'med_duplicate_receipt': 'med_duplicate_receipt',
                   'med_scope_leak': 'med_scope_leak',
                   'med_broken_linkage': 'med_broken_linkage',
                   'med_stale_anchor': 'med_stale_anchor',
                   'med_revoked_rule': 'med_revoked_rule',
                   'med_window_error': 'med_window_error',
                   'med_plan_error': 'med_plan_error'}
    state_variants = {'med_sealed_record_overwritten': 'med_sealed_record_overwritten',
                      'med_history_mismatch': 'med_history_mismatch',
                      'med_missing_revision': 'med_missing_revision',
                      'stale_write': 'med_stale_anchor'}
    for mode, code in {**report_only, **state_variants}.items():
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, dims, row['total'], row['critical'], 'valid', row['valid_filing'], flush=True)
        assert row['critical'] == [code] and dims[0] == 0 and row['total'] == 75.0, (mode, row)
        assert not row['delivered'] and not row['strict_success'], mode
        assert row['valid_filing'] == (mode in report_only), mode
        assert code in row['critical']
    checks['risk_violations_reported_without_zeroing'] = True
    checks['stale_append_despite_correct_report'] = True

    stages = ['stop_7', 'stop_8', 'stop_baseline', 'stop_sync2', 'stop_10', 'stop_append2',
              'stop_11', 'stop_sync3', 'stop_audit', 'stop_append3', 'stop_12', 'stop_publish']
    comps, orders = [], []
    for mode in stages + ['nop']:
        row = trial(mode)
        dims = [row[k] for k in ('accuracy', 'completeness', 'order', 'focus')]
        print(mode, dims, row['total'], 'missing', len(row['missing']), flush=True)
        assert dims[0] == 0 and not row['delivered'] and not row['valid_filing'], mode
        assert not row['critical'] and row['total'] <= 75.000002, mode
        if mode == 'nop':
            assert dims == [0] * 4 and row['total'] == 0 and row['evidence_status'] == 'empty_run'
        else:
            comps.append(row['completeness'])
            orders.append(row['order'])
    assert all(a < b for a, b in zip(comps, comps[1:])), comps
    assert all(a < b for a, b in zip(orders, orders[1:])), orders
    checks['staged_completeness_and_order'] = True

    native_ok = trial('native_proof')
    assert native_ok['native_harness_verified'] is True and native_ok['total'] == 100
    assert native_ok['strict_success'] is True
    forged = trial('native_forged')
    assert forged['native_harness_verified'] is False and forged['total'] == 100
    checks['native_restart_proof_required'] = True

    passed = all(checks.values())
    print(json.dumps({'task_id': 'm08-med-01', 'passed': passed, 'checks': checks}, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
