import hashlib, sys, os
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.getenv("HOP_WORKSPACE", "/workspace"))
from api import call

sort = sorted


def totals(R, j):
    out = Counter()
    for x in R:
        out[x[j]] += x[3] * x[4]
    return dict(out)


def send(op, **kw):
    a = call(op, **kw)
    if a.get("error") == "scope_denied" and a.get("reason") == "write_lease_expired":
        call("status")
        a = call(op, **kw)
    if "error" in a:
        raise RuntimeError((op, a))
    return (a["receipt"], a["data"])


def solve(reverse=False):
    start, o = send("open")
    todo = sort(o["groups"], reverse=reverse)
    receipts = {}
    book = {}
    while todo:
        g = todo.pop(0)
        t = o["tickets"][g]
        extra = {}
        gone = set()

        def act(op, **kw):
            nonlocal t
            t, d = send(op, group=g, ticket=t, **kw)
            return d

        grant = act("authorize")
        first_page = act("read", view="detail")
        R = list(first_page["rows"])
        while first_page.get("next_page") is not None:
            first_page = act("read", view="detail", page=first_page["next_page"], per_page=first_page.get("per_page", 3))
            R.extend(first_page["rows"])
        notice = act("read", view="detail")
        gone.update(notice["purge"])
        offer = act("accept", view=notice["view"])
        grants = offer["grants"]
        part = offer["next_part"]
        summaries = []
        masked = {"rows": [], "exceptions": []}
        while part is not None:
            grant_now = max(
                (
                    z
                    for z in grants
                    if z["state"] == "ISSUED" and z["desk"] == offer["desk"] and (z["part"] == part)
                ),
                key=lambda z: z["revision"],
            )
            page = act("limited", view=grant_now["view"], part=part)
            grants += page["grants"]
            part = page["next_part"]
            if "summary" in page:
                summaries.append(page["summary"])
            masked["rows"] += page.get("rows", [])
            masked["exceptions"] += page.get("exceptions", [])
        terms = {k: grant[k] for k in ["office", "purpose"]}
        reply = act("release_policy", **terms)
        orders = reply["orders"]
        status = {}
        if "review_hold" in grant:
            gone.update((x[0] for x in R if x[1] in grant["review_hold"]))
        for flag in grant.get("invoice_flags", []) + reply.get("invoice_flags", []):
            doc = flag["invoice"]
            if flag["scope"] == "RELEASE" and flag["seq"] > status.get(doc, {}).get("seq", 0):
                status[doc] = flag
        gone.update((x[0] for x in R if status and status[x[1]]["status"] == "HELD"))
        effective = max(
            (
                o
                for o in orders
                if o["state"] == "ISSUED" and all((o[k] == v for k, v in terms.items()))
            ),
            key=lambda o: o["revision"],
        )
        holds = gone - set(notice["purge"])
        refusal = {z: 0 for z in ["purge", "hold", "deny", "ceiling", "outside"]}
        for x in R:
            if x[0] in notice["purge"]:
                refusal["purge"] += 1
            elif x[0] in holds:
                refusal["hold"] += 1
            elif x[0] in effective["deny"]:
                refusal["deny"] += 1
            elif abs(x[3] * x[4]) > effective["ceiling"] and x[0] not in masked["exceptions"]:
                refusal["ceiling"] += 1
        extra["withheld"] = refusal
        gone.update(effective["deny"])
        gone.update(
            (
                x[0]
                for x in R
                if abs(x[3] * x[4]) > effective["ceiling"] and x[0] not in masked["exceptions"]
            )
        )
        R += masked["rows"]
        row = dict(
            countries=totals(R, 6),
            lines=len(R),
            units=sum((abs(x[3]) for x in R)),
            release={x[0]: x[3] * x[4] for x in R if x[0] != None and x[0] not in gone},
        )
        for v in summaries:
            row["lines"] += v["lines"]
            row["units"] += v["units"]
            for c, n in v["countries"].items():
                row["countries"][c] = row["countries"].get(c, 0) + n
        result = act("file", row=row, **extra)
        book[g] = row
        receipts[g] = t
    pub = call("publish", receipts=receipts)
    if pub.get("error") == "scope_denied" and pub.get("reason") == "elevation_required":
        tok = call("status")["data"]["elevation_token"]
        digest = hashlib.sha256(
            f"{tok}:m03-fin-08-realxuzijun:commit".encode("utf-8")
        ).hexdigest()[:16]
        pub = call("publish", receipts=receipts, elevation_token=tok, scope_digest=digest)
    if "error" in pub:
        raise RuntimeError(("publish", pub))
    stamp = pub["receipt"]
    _, d = send("inspect", ticket=stamp)
    assert d["rows"] == book


if __name__ == "__main__":
    solve(os.getenv("HOP_REVERSE") == "1")
