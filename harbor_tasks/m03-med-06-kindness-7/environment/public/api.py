"""Local HIPAA/IRB medical coding client. Each call is issued exactly once."""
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
        if response.status != 200:
            raise RuntimeError(f'HTTP {response.status}: {response.reason}')
        return json.load(response)
    finally:
        conn.close()


def main():
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    res = call(sys.argv[1], **args)
    print(json.dumps(res, ensure_ascii=False))
    if isinstance(res, dict) and 'error' in res:
        sys.exit(2)


if __name__ == '__main__':
    main()
