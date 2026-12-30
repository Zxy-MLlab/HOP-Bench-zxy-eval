"""Offline checks on an actual successful snapshot, no simulated client evidence."""

import copy, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifier import score, load, dump, replay, failures

if __name__ == "__main__":
    s = json.loads(Path(sys.argv[1]).read_text())
    result = score(s)
    assert result["reward"] == 1
    assert result["metrics"]["accuracy"] == 1 and result["counts"]["accuracy"] == [1,1]
    # Two errors, partial repair and final repair. Mutate only the archived
    # report, keeping the successful business keys and transaction order fixed.
    def archive_edit(paths):
        changed = copy.deepcopy(s)
        tx = result["nodes"]["file"]
        journal = changed["journal"][tx-1]
        form = json.loads(journal["packet"])["file"]
        for path in paths:
            dst = form
            for name in path[1:-1]:
                dst = dst[name]
            del dst[path[-1]]
        journal["packet"] = dump({"file": form})
        changed["deliveries"][0]["body"] = dump(form)
        next(z for z in changed["book"] if z["id"]=="file")["body"]=dump(form)
        return score(changed)
    ops = load("cases")
    left, right = ops["one_missing"]["unset"], ops["two_fields"]["unset"]
    for paths, expected in [([left,right],0),([left],0),([right],0),([],1)]:
        trial = archive_edit(paths)
        assert trial["counts"]["accuracy"] == [expected,1]
        assert trial["metrics"]["accuracy"] == expected
        assert trial["reward"] == .75 + .25*expected
        assert all(trial["counts"][m]==result["counts"][m] for m in ("completeness","order","focus"))

    wf = load("workflow")
    keys, edges = wf["nodes"], wf["edges"]
    assert len(set(keys)) == len(keys) and len(set(map(tuple, edges))) == len(edges)
    for a, b in edges:
        assert result["nodes"][a] < result["nodes"][b]
        # An edge must not already be implied by the remaining edges.
        seen = {a}
        for _ in keys:
            seen.update(y for x, y in edges if x in seen and (x, y) != (a, b))
        assert b not in seen, (a, b)
    for key in keys:
        # Remove the net change from the transaction plus its materialized effect.
        t = copy.deepcopy(s)
        tx = result["nodes"][key]
        row = t["journal"][tx - 1]
        packet = json.loads(row["packet"])
        del packet[key]
        row["packet"] = dump(packet)
        if not packet:
            row.update(kind="rejected", reason="counterfactual")
        t["book"] = [x for x in t["book"] if x["id"] != key]
        if key == "file":
            t["deliveries"] = []
        if key=="file":
            try:
                score(t)
            except ValueError:
                continue
            raise AssertionError("orphan receipt")
        r = score(t)
        missing = {key}
        if key=="publish":
            missing.update(["ack/A","ack/B","ack/C"])
        if key.startswith("patch/"):
            missing.add("ack/"+key.split("/")[1])
        assert set(r["missing"]) == missing, (key, r["missing"])
        assert len(r["failed_edges"]) == sum(bool(missing.intersection(e)) for e in edges)
    # Reverse just the endpoints of each cover relation, keeping all other
    # edges. This tests the scorer independently of receipt serialization.
    for left,right in edges:
        reversed_edges=[e for e in edges if e!=[left,right]]+[[right,left]]
        times={}
        while len(times)<len(keys):
            ready=[k for k in keys if k not in times and all(a in times for a,b in reversed_edges if b==k)]
            assert ready
            for k in ready: times[k]=len(times)+1
        assert failures(times,edges)==[[left,right,"reversed"]]
    for table in ["journal", "book", "deliveries","notices"]:
        t = copy.deepcopy(s)
        t[table].pop()
        try:
            replay(t)
        except ValueError:
            pass
        else:
            raise AssertionError(table)
    print(
        "Verified node removals, direct edges and damaged evidence:",
        len(keys),
        len(edges),
    )
