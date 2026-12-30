"""Alternative valid ordering: sign individually in reverse parent-first waves, impact before exception_notes."""
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, "/solution")
import oracle as o
from desk import post, state

op = json.loads(Path("/workspace/archive/opening.json").read_text())
books, parents = op["books"], op["parents"]
docs = dict(op["first_four"])
digests = {b: hashlib.sha256(json.dumps(docs[b], sort_keys=True).encode()).hexdigest() for b in docs}
exc4 = {r["exception"] for b in books[:4] for r in docs[b] if "exception" in r}
post({"initial": {b: {"digest": digests[b], "count": sum(1 for r in docs[b] if r["ref"] not in exc4 and not r["hold"] and r["months"] >= (8 if r["v"] == 1 else 12)), "volume": sum(r["copies"] for r in docs[b] if r["ref"] not in exc4 and not r["hold"] and r["months"] >= (8 if r["v"] == 1 else 12))} for b in books[:4]}})
amd = state()["notices"]["amendment"]
docs.update(amd["last_four"])
for b in books[4:]:
    digests[b] = hashlib.sha256(json.dumps(docs[b], sort_keys=True).encode()).hexdigest()
for b in reversed([x for x in books if x not in parents]):
    post({f"sign/{b}": {"digest": digests[b], "version": 2}})
for b in reversed([x for x in books if x in parents]):
    post({f"sign/{b}": {"digest": digests[b], "version": 2}})
_ = state()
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
    for x in dockets[k]["issued"]:
        issued[x["id"]] = x
active = [issued[oid] for oid in sorted(set(issued) - canceled)]
orig_sel, orig_act, _ = o.calc_ledger(books, parents, docs, amd["patch"], excluded, [])
fin_sel, fin_act, fin_vol = o.calc_ledger(books, parents, docs, amd["patch"], excluded, active)
imp = {}
for b in books:
    ch = sorted(k for k, v in orig_sel[b].items() if fin_sel[b].get(k) != v)
    if ch or fin_act[b] != orig_act[b]:
        imp[b] = {"refs": ch, "action": fin_act[b]}
for b in [x for x in books if parents.get(x) not in imp and x in imp]:
    post({f"impact/{b}": imp[b]})
for b in [x for x in books if parents.get(x) in imp and x in imp]:
    post({f"impact/{b}": imp[b]})
post({"exception_notes": pos})
rep = {"counts": {b: len(fin_sel[b]) for b in books}, "volume": fin_vol, "action": fin_act, "sample_delta": deltas}
post({"file": rep})
post({"inspect": True})
post({"inspect": True})
