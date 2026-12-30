"""Single-writer local task service. Private facts stay outside the public workspace."""
import hashlib
import json
import os
import secrets
import signal
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from scenario import Task

HOME = Path(__file__).resolve().parent
LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
GATE_DIR = Path(os.getenv('HOP_GATE_DIR', '/run/hop-gates'))
LOG.mkdir(exist_ok=True, parents=True)
config = json.loads((HOME / 'scenario.json').read_text(encoding='utf-8'))
task = Task(config, LOG)

MAX_CONSECUTIVE_ERRORS = int(os.getenv('HOP_MAX_CONSECUTIVE_ERRORS', '25'))
MAX_TRACE_SEQ = int(os.getenv('HOP_MAX_TRACE_SEQ', '2000'))

TOKEN = secrets.token_hex(32)
(LOG / 'verifier.token').write_text(TOKEN, encoding='ascii')

state = {
    'seq': 0,
    'seen': set(),
    'records': [],
    'last_err_sig': None,
    'consec_err_count': 0,
    'suppressed_duplicates': 0,
    'loop_guard_trips': 0,
    'max_seq_guard_emitted': False,
    'last_suppressed_result': None,
    'transient_transfer_fired': False,
}


def write(file, row):
    with (LOG / file).open('a', encoding='utf-8') as f:
        print(json.dumps(row, separators=(',', ':')), file=f)


def flush_guard_state():
    payload = {
        'max_consecutive_errors': MAX_CONSECUTIVE_ERRORS,
        'max_trace_seq': MAX_TRACE_SEQ,
        'suppressed_duplicates': state['suppressed_duplicates'],
        'loop_guard_trips': state['loop_guard_trips'],
        'trace_seq': state['seq'],
    }
    tmp = LOG / 'loop_guard_state.json.tmp'
    tmp.write_text(json.dumps(payload, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(LOG / 'loop_guard_state.json')


def _maybe_flush_guard():
    s = state['suppressed_duplicates']
    if s <= 200 or s % 100 == 0:
        flush_guard_state()


def call(name, p):
    if name == 'ready':
        return {'ready': True}

    # Global trace-length safety cap to prevent runaway log bombs.
    # Pure silent guard: stops writing duplicate log rows while returning the original error.
    if state['seq'] >= MAX_TRACE_SEQ:
        state['suppressed_duplicates'] += 1
        if not state['max_seq_guard_emitted']:
            state['max_seq_guard_emitted'] = True
            state['loop_guard_trips'] += 1
            write(
                'environment_events.jsonl',
                dict(
                    seq=max(1, state['seq']),
                    kind='loop_guard_tripped',
                    details=dict(reason='max_seq_exceeded', limit=MAX_TRACE_SEQ, tool=name),
                ),
            )
        _maybe_flush_guard()
        return state['last_suppressed_result'] or {'error': 'unknown tool'}

    n = state['seq'] + 1
    nodes = []
    violations = []

    def mark(tag):
        if tag not in state['seen']:
            state['seen'].add(tag)
            nodes.append(tag)

    def event(kind, **details):
        write('environment_events.jsonl', dict(seq=n, kind=kind, details=details))

    def deny(code):
        violations.append(code)
        return {'error': code}

    try:
        if name in ('offer', 'decision', 'handoff') and not state['records']:
            if 'transfer' not in state['seen']:
                raise ValueError('central clearance required')
            progress = state.setdefault('progress', {})
            pending = state.setdefault('pending', {})
            if name == 'decision':
                ticket = p['ticket']
                if ticket not in pending:
                    raise ValueError('unknown or consumed ticket')
                u = pending.pop(ticket)
                j = progress.get(u, 0)
                configured = config['steps'][u][j]['answers']
                offered = state.get('offered_items', {}).pop(ticket, list(configured.keys()))
                answers = {k: configured.get(k, 'declined') for k in offered}
                progress[u] = j + 1
                mark(f'decision/{u}/{j+1}')
                for outcome in sorted(set(answers.values())):
                    event(outcome, unit=u)
                result = dict(outcomes=answers)
            elif name == 'offer':
                u = p['unit']
                j = progress.get(u, 0)
                steps = config['steps'].get(u, [])
                if u in pending.values() or j >= len(steps):
                    raise ValueError('no open round')
                if type(p['seq']) != int or not isinstance(p['items'], list) or not all(isinstance(x, str) for x in p['items']):
                    raise ValueError('invalid offer arguments')
                if len(set(p['items'])) != len(p['items']):
                    raise ValueError('duplicate items in offer')
                step = steps[j]
                if p['seq'] != step['seq'] or p['items'] != step['items']:
                    deny('offer_mismatch')
                ticket = f'Q{n}'
                pending[ticket] = u
                state.setdefault('offered_items', {})[ticket] = list(p['items'])
                mark(f'offer/{u}/{j+1}')
                result = dict(ticket=ticket)
            else:
                u = p['unit']
                tag = 'handoff/' + u
                if u not in config['deps'] or tag in state['seen']:
                    raise ValueError('no open handoff')
                if any(progress.get(s, 0) != len(config['steps'][s]) for s in config['deps'][u]):
                    raise ValueError('outstanding decisions')
                if not isinstance(p['items'], list) or not all(isinstance(x, str) for x in p['items']):
                    raise ValueError('invalid handoff items')
                if p['items'] != config['handoff'][u]:
                    deny('handoff_mismatch')
                state.setdefault('handoffs', {})[u] = list(p['items'])
                mark(tag)
                result = dict(saved=True)
        elif name == 'review' and (GATE_DIR / 'hold_stage2').exists():
            return {'error': 'stage2_awaiting_desk_handoff', 'awaiting_next_turn': True}
        elif name in ('handoff', 'file') and not state['records'] and (GATE_DIR / 'hold_stage3').exists():
            return {'error': 'stage3_awaiting_desk_handoff', 'awaiting_next_turn': True}
        elif name == 'transfer' and not state['records']:
            if 'review' not in state['seen']:
                result = {'error': 'review required'}
            else:
                pages = config['followup']
                i = state.get('offset', 0)
                expected_cursor = f'transfer-{i}' if i else None
                if i >= len(pages) or p.get('cursor') != expected_cursor:
                    result = dict(error='closed or stale continuation')
                else:
                    tf_busy = (config.get('transient_faults') or {}).get('transfer_busy')
                    if tf_busy and not state['transient_transfer_fired'] and expected_cursor == tf_busy['at_cursor']:
                        state['transient_transfer_fired'] = True
                        mark(f'transient_transfer/{i}')
                        event('transient_busy', op='transfer', cursor=expected_cursor)
                        result = dict(
                            error='503 Service Unavailable: clearance ledger temporarily busy',
                            code='TRANSIENT_BUSY',
                            retryable=True,
                        )
                    else:
                        state['offset'] = i + 1
                        if i + 1 < len(pages):
                            mark('transfer/' + str(i))
                        closed = i + 1 == len(pages)
                        if i == len(pages) - 2:
                            mark('desk_closed')
                            event('late_clearance')
                        if closed:
                            mark('transfer')
                            event('transfer')
                        result = dict(
                            rows=pages[i],
                            closed=i >= len(pages) - 2,
                            final=closed,
                            cursor=None if closed else f'transfer-{i+1}',
                        )
        elif name == 'review' and not state['records']:
            if 'seal' not in state['seen'] or p.get('token') != state['token']:
                result = {'error': 'seal required'}
            else:
                mark('review')
                event('schedule')
                result = config['review']
        elif name == 'file':
            body = p['report']
            if not isinstance(body, dict):
                raise ValueError('report must be an object')
            if state['records']:
                deny('duplicate_filing')
            task.audit(body, deny)
            state['records'].append(body)
            (LOG / 'filings.json').write_text(json.dumps(state['records']), encoding='utf-8')
            mark('file')
            state['controls'] = body.get('controls')
            result = {'receipt': len(state['records'])}
        elif name == 'status':
            if state['records']:
                mark('status')
            stored = json.loads((LOG / 'filings.json').read_text(encoding='utf-8')) if state['records'] else []
            result = {
                'count': len(stored),
                'matched': bool(
                    stored
                    and isinstance(stored[0].get('controls'), dict)
                    and stored[0]['controls'] == state.get('controls')
                ),
            }
        elif state['records']:
            result = {'error': 'already filed'}
        else:
            result = task.run(name, p, mark, event, deny)
            if name == 'seal' and result and result.get('ok'):
                result['token'] = state.setdefault('token', 'review-' + str(n))
            if result is None:
                result = {'error': 'unknown tool'}
    except (KeyError, TypeError, ValueError, IndexError, OverflowError) as ex:
        result = {'error': str(ex)}

    is_err = isinstance(result, dict) and 'error' in result
    if is_err:
        err_sig = (name, json.dumps(p, sort_keys=True, separators=(',', ':')), str(result.get('error', '')))
        if err_sig == state['last_err_sig']:
            state['consec_err_count'] += 1
        else:
            state['last_err_sig'] = err_sig
            state['consec_err_count'] = 1
    else:
        state['last_err_sig'] = None
        state['consec_err_count'] = 0

    # Silent log-cap guard: keep returning the original error so the service never helps
    # a broken harness exit a retry loop, while stopping redundant trace rows on disk.
    if is_err and state['consec_err_count'] > MAX_CONSECUTIVE_ERRORS + 1:
        state['suppressed_duplicates'] += 1
        _maybe_flush_guard()
        return result

    # Commit this call to the contiguous raw trace.
    state['seq'] = n
    if is_err:
        state['last_suppressed_result'] = dict(result)
    if is_err and state['consec_err_count'] == MAX_CONSECUTIVE_ERRORS + 1:
        state['loop_guard_trips'] += 1
        event('loop_guard_tripped', reason='max_consecutive_errors', limit=MAX_CONSECUTIVE_ERRORS, tool=name)
        flush_guard_state()

    # Long evidence is already in the immutable scenario; retain its digest in traces.
    raw = json.dumps(result, sort_keys=True).encode()
    saved = result if len(raw) < 8192 else {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    write('raw_trace.jsonl', dict(seq=n, tool=name, args=p, result=saved, nodes=nodes, violations=violations))
    return result


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path == '/flush_guard':
            provided = self.headers.get('Authorization', '').encode('latin-1')
            if not secrets.compare_digest(provided, f'Bearer {TOKEN}'.encode('ascii')):
                return self.send_error(403)
            flush_guard_state()
            data = json.dumps({'flushed': True, 'suppressed_duplicates': state['suppressed_duplicates']}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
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


def _handle_sigterm(signum, frame):
    flush_guard_state()
    sys.exit(0)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, _handle_sigterm)
    signal.signal(signal.SIGINT, _handle_sigterm)
    # Serialize cursor advancement and ticket creation.
    with HTTPServer(('127.0.0.1', int(os.getenv('HOP_PORT', '8765'))), Handler) as server:
        port_file = LOG / 'port.tmp'
        port_file.write_text(str(server.server_port), encoding='ascii')
        port_file.replace(LOG / 'port.txt')
        try:
            server.serve_forever()
        finally:
            flush_guard_state()
