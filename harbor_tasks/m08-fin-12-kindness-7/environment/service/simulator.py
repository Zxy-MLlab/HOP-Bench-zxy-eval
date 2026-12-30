"""Loopback HTTP front end. A checkpoint fully stops the current business process."""
import json
import os
import socket
import socketserver
import struct
import subprocess
import sys
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import ledger_db as db

LOG = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
worker = None
lock = threading.Lock()


def call(op, p, peer=None):
    global worker
    trusted = sys.platform.startswith('linux') and peer is not None
    local = p.pop('_local_client', None)
    p['_shift_peer'] = peer if sys.platform.startswith('linux') else local
    p['_shift_trusted'] = trusted
    if op == 'ready':
        return dict(ready=True)
    with lock:
        if worker is None:
            worker = subprocess.Popen(
                [sys.executable, '-B', str(Path(__file__).with_name('worker.py'))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        worker.stdin.write((json.dumps(dict(op=op, **p)) + '\n').encode('ascii'))
        worker.stdin.flush()
        line = worker.stdout.readline()
        if not line:
            proc, worker = worker, None
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.wait(timeout=8)
            proc.stdout.close()
            raise RuntimeError('worker failed')
        result = json.loads(line)
        if result.get('status') in ('SAVED', 'FILED'):
            proc, worker = worker, None
            try:
                proc.stdin.close()
            except Exception:
                pass
            code = proc.wait(timeout=10)
            proc.stdout.close()
            if code:
                raise RuntimeError('worker failed')
        return result


def stop_worker():
    global worker
    if worker is not None:
        proc, worker = worker, None
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()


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
            if not 0 < length <= 262144:
                return self.send_error(413)
            fields = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(fields, dict) or not isinstance(fields.get('op'), str):
                return self.send_error(400)
        except (ValueError, RecursionError):
            return self.send_error(400)
        op = fields.pop('op')
        result = call(op, fields)
        data = json.dumps(result).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Shift(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(12)
        creds = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        pid = struct.unpack('3i', creds)[0]
        fields = json.loads(self.rfile.readline(262145))
        op = fields.pop('op')
        result = call(op, fields, pid) if op in ('save', 'resume') else {'error': 'use HTTP'}
        self.wfile.write(json.dumps(result).encode() + b'\n')


def main():
    os.umask(0o077)
    LOG.mkdir(parents=True, exist_ok=True)
    db.connect().close()
    with ExitStack() as stack:
        server = stack.enter_context(
            HTTPServer(('127.0.0.1', int(os.getenv('HOP_PORT', '8765'))), Handler))
        port = str(server.server_port)
        servers = [server]
        if sys.platform.startswith('linux'):
            servers.append(stack.enter_context(
                socketserver.UnixStreamServer(chr(0) + 'hop-shift-' + port, Shift)))
        (LOG / 'port.txt').write_text(port, encoding='ascii')
        threads = [threading.Thread(target=s.serve_forever, kwargs={'poll_interval': 0.1},
                                    daemon=True) for s in servers]
        for thread in threads:
            thread.start()
        if '--self-check' in sys.argv:
            done = threading.Event()

            def watch():
                try:
                    sys.stdin.buffer.read(1)
                except Exception:
                    pass
                done.set()

            threading.Thread(target=watch, daemon=True).start()
            try:
                while not done.wait(0.2):
                    pass
            finally:
                for s in servers:
                    s.shutdown()
        else:
            try:
                threads[0].join()
            except KeyboardInterrupt:
                pass
            finally:
                for s in servers:
                    s.shutdown()
        stop_worker()


if __name__ == '__main__':
    main()
