import os, sys, json, hashlib, urllib.request

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(op, **fields):
    url = "http://127.0.0.1:" + os.environ.get("HOP_PORT", "8765") + "/call"
    data = json.dumps(dict(op=op, **fields)).encode()
    with _opener.open(url, data, timeout=25) as response:
        return json.load(response)


def call(op, **kwargs):
    response = request(op, **kwargs)
    if "error" in response:
        raise RuntimeError((op, response))
    return response


DIRECTION = -1 if os.environ.get("HOP_REVERSE") == "1" else 1


def calculate(d, stage):
    out = {}
    for depot in d["depots"]:
        k = depot["id"]
        layers = {}
        price = {}
        uses = {}
        expense = short = 0
        for r in sorted([m for m in d["movements"] if m["depot"] == k], key=lambda r: r["seq"]):
            left = r["qty"]
            mid = r["id"]
            if r["kind"] == "IN":
                layers[mid] = left
                price[mid] = r["price"]
            elif r["kind"] == "OUT":
                uses[mid] = []
                order = list(layers)
                if stage and depot["region"] == "W" and r["seq"] >= 6:
                    order.reverse()
                for x in order:
                    n = min(left, layers[x])
                    layers[x] -= n
                    expense += n * price[x]
                    left -= n
                    uses[mid].append((x, n))
                short += left
            else:
                for x, n in reversed(uses[r["ref"]]):
                    take = min(left, n)
                    layers[x] += take
                    expense -= take * price[x]
                    left -= take
        out[k] = dict(
            layers={x: u for x, u in layers.items() if u},
            value=sum(price[x] * u for x, u in layers.items()),
            shortage=short,
            expense=expense,
        )
    return out


def canonical_sha256(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def run():
    ticket = call("open")["receipt"]
    state = {}
    prev = {}
    session = None
    stage0_fragment = None
    merged = None
    saved_rows = {}
    saved_delta = {}
    saved_cut_digest = {}
    for i in range(3):
        restore_receipt = ticket
        if i == 2:
            plan2 = {
                "stage": 2,
                "pre_cut_record1_sha256": canonical_sha256(saved_rows[1]),
                "pre_cut_record1_changed": saved_delta[1],
                "prior_cut_digest": saved_cut_digest[1],
            }
            call("reconcile", ticket=restore_receipt, plan=plan2)
        info = call("begin", ticket=restore_receipt)
        begin_ticket = info["receipt"]
        notice = info["data"]
        if i == 0:
            session = notice["session"]
            stage0_fragment = notice["fragment"]
        tails = {}
        for x in notice["streams"][::DIRECTION]:
            cursor = None
            for j in range(100):
                page = call("read", ticket=begin_ticket, stream=x, index=j, cursor=cursor)
                cursor = page["receipt"]
                for r in page["data"]["items"]:
                    k = r["id"]
                    if r.get("tombstone"):
                        state[x].pop(k, None)
                    elif r.get("source") != "mirror":
                        state.setdefault(x, {})[k] = r
                if page["data"]["last"]:
                    break
            tails[x] = cursor
        rows = calculate({k: list(v.values()) for k, v in state.items()}, i)
        delta = sorted(k for k in rows if prev.get(k) != rows[k])
        if i == 1:
            plan1 = {
                "stage": 1,
                "pre_cut_record0_sha256": canonical_sha256(saved_rows[0]),
                "streams": sorted(merged),
                "segment_counts": {k: len(v) for k, v in sorted(merged.items())},
                "depot_totals": {
                    k: {"value": v["value"], "expense": v["expense"]}
                    for k, v in sorted(rows.items())
                },
            }
            call("reconcile", ticket=restore_receipt, plan=plan1)
        stamp = call("record", ticket=begin_ticket, rows=rows, changed=delta, tails=tails)["receipt"]
        saved_rows[i] = rows
        saved_delta[i] = delta
        if i < 2:
            stop = call("cut", stamp=stamp)
            saved_cut_digest[i] = stop["data"]["digest"]
            resume = call(
                "restore",
                cut=stop["receipt"],
                session=session,
                digest=stop["data"]["digest"],
            )
            ticket = resume["receipt"]
            if i == 0:
                merged = {
                    k: r + resume["data"]["fragment"][k] for k, r in stage0_fragment.items()
                }
            prev = resume["data"]["history"][str(i)]["rows"]
        else:
            return call(
                "publish", seals={"record:2": stamp, "restore:2": restore_receipt}, rows=rows
            )


if __name__ == "__main__":
    print(run())
