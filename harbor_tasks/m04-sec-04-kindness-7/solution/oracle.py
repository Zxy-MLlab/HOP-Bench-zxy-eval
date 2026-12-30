"""Dynamic solver for dual-version retention policy and exception freeze propagation."""
import hashlib, json, os
from pathlib import Path
from desk import post, state


def calc_ledger(books, parents, docs, patch, excluded, active_orders):
    sel, act, vol = {}, {}, {}
    for b in books:
        local = {}
        rules = [o for o in active_orders if o["book"] == b]
        thr = patch.get(b, {"before": 8, "after": 12})
        for r in docs[b]:
            if r["ref"] in excluded:
                continue
            m = thr["before" if r["v"] == 1 else "after"]
            for o in rules:
                if o["version"] == r["v"]:
                    m = max(m, o["minimum"])
            if not r["hold"] and r["months"] >= m:
                local[r["ref"]] = r["copies"]
        sel[b] = local
        vol[b] = sum(local.values())
        act[b] = "hold" if len(local) > 250 or act.get(parents.get(b)) == "hold" else "eligible"
    return sel, act, vol


def main():
    op = json.loads((Path(os.environ.get("ARCHIVE_DIR", "/workspace/archive")) / "opening.json").read_text())
    books, parents = op["books"], op["parents"]
    docs = dict(op["first_four"])
    digests = {b: hashlib.sha256(json.dumps(docs[b], sort_keys=True).encode()).hexdigest() for b in docs}
    exc4 = {r["exception"] for b in books[:4] for r in docs[b] if "exception" in r}
    init_map = {}
    for b in books[:4]:
        loc = [r for r in docs[b] if r["ref"] not in exc4 and not r["hold"] and r["months"] >= (8 if r["v"] == 1 else 12)]
        init_map[b] = {"digest": digests[b], "count": len(loc), "volume": sum(r["copies"] for r in loc)}
    post({"initial": init_map})
    amd = state()["notices"]["amendment"]
    docs.update(amd["last_four"])
    for b in books[4:]:
        digests[b] = hashlib.sha256(json.dumps(docs[b], sort_keys=True).encode()).hexdigest()
    # Parents strictly before children
    post({f"sign/{b}": {"digest": digests[b], "version": 2} for b in books if b not in parents})
    post({f"sign/{b}": {"digest": digests[b], "version": 2} for b in books if b in parents})
    dockets = state()["notices"]["dockets"]["by_key"]
    rows = {r["ref"]: r for b in books for r in docs[b]}
    excluded = {r["exception"] for r in rows.values() if "exception" in r}
    pairs = dict(amd["backcheck"])
    revs = dict.fromkeys(pairs, 1)
    for pg in amd["change_pages"]:
        for row in pg:
            k = row["key"]
            if row["status"] == "signed" and row["revision"] > revs[k]:
                revs[k] = row["revision"]
                pairs[k] = row["value"]
    deltas = {k: rows[p["current"]]["months"] - rows[p["baseline"]]["months"] for k, p in sorted(pairs.items())}
    pos = {k: d for k, d in deltas.items() if d > 0}
    issued, canceled = {}, set()
    for k in pos:
        canceled.update(dockets[k]["withdrawn"])
        for o in dockets[k]["issued"]:
            issued[o["id"]] = o
    active = [issued[oid] for oid in sorted(set(issued) - canceled)]
    orig_sel, orig_act, _ = calc_ledger(books, parents, docs, amd["patch"], excluded, [])
    fin_sel, fin_act, fin_vol = calc_ledger(books, parents, docs, amd["patch"], excluded, active)
    post({"exception_notes": pos})
    imp = {}
    for b in books:
        ch = sorted(k for k, v in orig_sel[b].items() if fin_sel[b].get(k) != v)
        if ch or fin_act[b] != orig_act[b]:
            imp[b] = {"refs": ch, "action": fin_act[b]}
    for b in [x for x in books if parents.get(x) not in imp]:
        if b in imp:
            post({f"impact/{b}": imp[b]})
    for b in [x for x in books if parents.get(x) in imp]:
        if b in imp:
            post({f"impact/{b}": imp[b]})
    rep = {"counts": {b: len(fin_sel[b]) for b in books}, "volume": fin_vol, "action": fin_act, "sample_delta": deltas}
    ack = post({"file": rep})
    chk = post({"inspect": True})
    assert chk["publication_tx"] == ack["tx"] and chk["rows"] == rep and chk["filings"] == 1


if __name__ == "__main__":
    main()
