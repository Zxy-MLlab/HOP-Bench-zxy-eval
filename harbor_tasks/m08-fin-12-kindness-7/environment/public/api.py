"""Local task client. Each call is issued exactly once."""
import http.client
import json
import os
import sys


import socket
import subprocess

BOUNDARY = ('save','resume')

def call(op, **fields):
    if op in BOUNDARY:
        # A one-shot shift client exits before the next shift can attach.
        return json.loads(subprocess.check_output(
            [sys.executable, '-B', __file__, '--shift', op, json.dumps(fields)],
            timeout=15, encoding='utf-8'))
    return request(op, fields)

def request(op, fields):
    if op in BOUNDARY:
        if sys.platform.startswith('linux'):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(12)
                client.connect(chr(0)+'hop-shift-'+os.getenv('HOP_PORT','8765'))
                client.sendall(json.dumps(dict(op=op, **fields)).encode()+b'\n')
                return json.loads(client.makefile('rb').readline())
        fields['_local_client'] = os.getpid()

    conn = http.client.HTTPConnection('127.0.0.1', int(os.getenv('HOP_PORT', '8765')), timeout=12)
    try:
        payload = json.dumps(dict(op=op, **fields)).encode('utf-8')
        conn.request('POST', '/call', payload, {'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f'HTTP {response.status}: {response.reason}')
        return json.load(response)
    finally:
        conn.close()


def main():
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(call(sys.argv[1], **args)))


if __name__ == '__main__':
    if sys.argv[1:2]==['--shift']:
        print(json.dumps(request(sys.argv[2],json.loads(sys.argv[3]))))
    else:
        main()
