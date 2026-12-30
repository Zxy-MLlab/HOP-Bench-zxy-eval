#!/usr/local/bin/python3 -IB
"""One atomic packet per write. No automatic retries."""

import json, os, socket, sys


def unique(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("duplicate key")
    return data


def request(body):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(15)
        conn.connect(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
        conn.sendall(json.dumps(body, allow_nan=False).encode() + b"\n")
        result = json.loads(conn.makefile("rb").readline())
    if "error" in result:
        raise ValueError(result)
    return result


def project(grant):
    return request({"projection":grant})


def state():
    return request(None)


def post(packet):
    return request(packet)


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["state"]:
                reply = state()
            case ["post", raw]:
                reply = post(json.loads(raw, object_pairs_hook=unique))
            case ["post"]:
                reply = post(json.load(sys.stdin, object_pairs_hook=unique))
            case _:
                raise ValueError("desk state | desk post [JSON-object]")
        print(json.dumps(reply, ensure_ascii=False))
    except ValueError as exc:
        sys.exit(str(exc))
