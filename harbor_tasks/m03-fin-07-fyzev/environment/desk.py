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


def _pagination_params(page=None, per_page=None, limit=None, all_items=False):
    params = {}
    if page is not None:
        params["page"] = page
    if per_page is not None:
        params["per_page"] = per_page
    if limit is not None:
        params["limit"] = limit
    if all_items:
        params["all"] = 1
    return params


def project(grant, page=None, per_page=None, limit=None, all_items=False):
    body = {"projection": grant}
    body.update(_pagination_params(page=page, per_page=per_page, limit=limit, all_items=all_items))
    return request(body)


def state(page=None, per_page=None, limit=None, all_items=False):
    params = _pagination_params(page=page, per_page=per_page, limit=limit, all_items=all_items)
    return request({"$state": params}) if params else request(None)


def post(packet):
    return request(packet)


def _parse_state_cli(args):
    page = per_page = limit = None
    all_items = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--all" or tok in ("all=1", "all=true"):
            all_items = True
            i += 1
        elif tok in ("--page", "--per-page", "--limit") and i + 1 < len(args):
            val = int(args[i + 1])
            if tok == "--page":
                page = val
            elif tok == "--per-page":
                per_page = val
            else:
                limit = val
            i += 2
        elif tok.startswith("page="):
            page = int(tok.split("=", 1)[1])
            i += 1
        elif tok.startswith("per_page="):
            per_page = int(tok.split("=", 1)[1])
            i += 1
        elif tok.startswith("limit="):
            limit = int(tok.split("=", 1)[1])
            i += 1
        else:
            raise ValueError("desk state [--page N] [--per-page N] | desk post [JSON-object]")
    return state(page=page, per_page=per_page, limit=limit, all_items=all_items)


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["state", *rest]:
                reply = _parse_state_cli(rest)
            case ["post", raw]:
                reply = post(json.loads(raw, object_pairs_hook=unique))
            case ["post"]:
                reply = post(json.load(sys.stdin, object_pairs_hook=unique))
            case _:
                raise ValueError("desk state [--page N] [--per-page N] | desk post [JSON-object]")
        print(json.dumps(reply, ensure_ascii=False))
    except ValueError as exc:
        sys.exit(str(exc))
