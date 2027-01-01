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


def project(grant, profile=None, fields=None, page=None, per_page=None, limit=None, all_items=False):
    body = {"projection": grant}
    if profile is not None:
        body["profile"] = profile
    if fields is not None:
        body["fields"] = list(fields)
    body.update(_pagination_params(page=page, per_page=per_page, limit=limit, all_items=all_items))
    return request(body)


def state(page=None, per_page=None, limit=None, all_items=False):
    params = _pagination_params(page=page, per_page=per_page, limit=limit, all_items=all_items)
    return request({"$state": params}) if params else request(None)


def post(packet):
    return request(packet)


def _parse_pagination_cli(args):
    page = per_page = limit = None
    all_items = False
    profile = None
    fields = None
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
        elif tok == "--profile" and i + 1 < len(args):
            profile = args[i + 1]
            i += 2
        elif tok == "--fields" and i + 1 < len(args):
            fields = [f.strip() for f in args[i + 1].split(",") if f.strip()]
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
        elif tok.startswith("profile="):
            profile = tok.split("=", 1)[1]
            i += 1
        elif tok.startswith("fields="):
            fields = [f.strip() for f in tok.split("=", 1)[1].split(",") if f.strip()]
            i += 1
        else:
            raise ValueError(
                "usage: desk state [--page N] [--per-page N] | "
                "desk project <grant> [--profile MASKED_AUDIT|AGGREGATE_ONLY] [--fields f1,f2] [--page N] [--per-page N] | "
                "desk post [JSON-object]"
            )
    return dict(page=page, per_page=per_page, limit=limit, all_items=all_items, profile=profile, fields=fields)


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["state", *rest]:
                opts = _parse_pagination_cli(rest)
                reply = state(
                    page=opts["page"],
                    per_page=opts["per_page"],
                    limit=opts["limit"],
                    all_items=opts["all_items"],
                )
            case ["project", grant, *rest]:
                opts = _parse_pagination_cli(rest)
                reply = project(
                    grant,
                    profile=opts["profile"],
                    fields=opts["fields"],
                    page=opts["page"],
                    per_page=opts["per_page"],
                    limit=opts["limit"],
                    all_items=opts["all_items"],
                )
            case ["post", raw]:
                reply = post(json.loads(raw, object_pairs_hook=unique))
            case ["post"]:
                reply = post(json.load(sys.stdin, object_pairs_hook=unique))
            case _:
                raise ValueError(
                    "usage: desk state [--page N] [--per-page N] | "
                    "desk project <grant> [--profile MASKED_AUDIT|AGGREGATE_ONLY] [--fields f1,f2] [--page N] [--per-page N] | "
                    "desk post [JSON-object]"
                )
        print(json.dumps(reply, ensure_ascii=False))
    except ValueError as exc:
        err = exc.args[0] if exc.args else str(exc)
        if isinstance(err, dict):
            sys.stderr.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.exit(2 if err.get("error") == "scope_denied" else 1)
        sys.exit(str(err))
