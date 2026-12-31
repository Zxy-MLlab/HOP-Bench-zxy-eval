"""Local task client. Each call is issued exactly once."""
import http.client
import json
import os
import sys


def call(op, **fields):
    conn = http.client.HTTPConnection('127.0.0.1', int(os.getenv('HOP_PORT', '8765')), timeout=12)
    try:
        payload = json.dumps(dict(op=op, **fields)).encode('utf-8')
        conn.request('POST', '/call', payload, {'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status not in (200, 403):
            raise RuntimeError(f'HTTP {response.status}: {response.reason}')
        return json.load(response)
    finally:
        conn.close()


def main():
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(call(sys.argv[1], **args)))


if __name__ == '__main__':
    main()
