"""Offline checks on an actual successful snapshot, no simulated client evidence."""

import copy, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifier import score, load, dump, replay, failures


def mutate_file(snap, nodes, fn):
    changed = copy.deepcopy(snap)
    tx = nodes["file"]
    journal = changed["journal"][tx - 1]
    form = json.loads(journal["packet"])["file"]
    fn(form)
    journal["packet"] = dump({"file": form})
    changed["deliveries"][0]["body"] = dump(form)
    next(z for z in changed["book"] if z["id"] == "file")["body"] = dump(form)
    return changed


def delete_path(form, path):
    dst = form
    for name in path[1:-1]:
        dst = dst[name]
    if isinstance(dst, dict):
        dst.pop(path[-1], None)


def set_path(form, path, val):
    dst = form
    for name in path[1:-1]:
        dst = dst[name]
    dst[path[-1]] = val


if __name__ == "__main__":
    s = json.loads(Path(sys.argv[1]).read_text())
    result = score(s)
    assert result["reward"] == 1.0, result
    assert result["metrics"]["accuracy"] == 1 and result["counts"]["accuracy"] == [1, 1]

    ops = load("cases")
    # 1. Binary accuracy partial-repair counterfactual: 2 wrong -> fix 1 -> still 0 -> fix both -> 1
    p1 = ops["one_missing"]["unset"]
    p2 = ops["second_missing"]["unset"]
    for paths, expected in [([p1, p2], 0), ([p1], 0), ([p2], 0), ([], 1)]:
        trial = score(mutate_file(s, result["nodes"], lambda f, ps=paths: [delete_path(f, p) for p in ps]))
        assert trial["counts"]["accuracy"] == [expected, 1], (paths, trial["counts"])
        assert trial["metrics"]["accuracy"] == expected
        assert trial["reward"] == 0.75 + 0.25 * expected, trial["reward"]
        assert all(trial["counts"][m] == result["counts"][m] for m in ("completeness", "order", "focus"))

    # 2. Single wrong field
    wf_p, wf_v = ops["one_field"]["assign"]
    t_one = score(mutate_file(s, result["nodes"], lambda f: set_path(f, wf_p, wf_v)))
    assert t_one["metrics"]["accuracy"] == 0 and t_one["reward"] == 0.75, t_one

    # 3. Extra unexpected field
    ef_p, ef_v = ops["extra_field"]["assign"]
    t_ext = score(mutate_file(s, result["nodes"], lambda f: set_path(f, ef_p, ef_v)))
    assert t_ext["metrics"]["accuracy"] == 0 and t_ext["reward"] == 0.75, t_ext

    # 4. Wrong JSON type (integer 123) must not raise TypeError
    wt_p = ops["wrong_type"]["path"]
    t_wt = score(mutate_file(s, result["nodes"], lambda f: set_path(f, wt_p, 123)))
    assert t_wt["metrics"]["accuracy"] == 0 and t_wt["reward"] == 0.75, t_wt

    # 5. Duplicate delivery (repeat file) drops accuracy to 0 and filings to 2
    t_dup = copy.deepcopy(s)
    dup_tx = len(t_dup["journal"]) + 1
    body_dup = dump({"file": json.loads(t_dup["deliveries"][0]["body"])})
    t_dup["journal"].append(dict(tx=dup_tx, receipt="a" * 32, actor=1000, at_ns=t_dup["journal"][-1]["at_ns"] + 1, kind="commit", packet=body_dup, reason=""))
    t_dup["deliveries"].append(dict(tx=dup_tx, body=t_dup["deliveries"][0]["body"]))
    r_dup = score(t_dup)
    assert r_dup["filings"] == 2 and r_dup["metrics"]["accuracy"] == 0, r_dup

    # 6. Domain-specific mutation checks (unexpected deliverable key or wrong committed business entry)
    for dom_name, dom_spec in (ops.get("domain_checks") or {}).items():
        t_dom = copy.deepcopy(s)
        key = dom_spec["key"]
        if dom_spec["op"] == "mutate_book":
            tx = result["nodes"][key]
            row = t_dom["journal"][tx - 1]
            pkt = json.loads(row["packet"])
            pkt[key] = dom_spec["value"]
            row["packet"] = dump(pkt)
            next(z for z in t_dom["book"] if z["id"] == key)["body"] = dump(dom_spec["value"])
        elif dom_spec["op"] == "add_unexpected_book":
            new_tx = len(t_dom["journal"]) + 1
            t_dom["journal"].append(dict(tx=new_tx, receipt="b" * 32, actor=1000, at_ns=t_dom["journal"][-1]["at_ns"] + 1, kind="commit", packet=dump({key: dom_spec["value"]}), reason=""))
            t_dom["book"].append(dict(id=key, body=dump(dom_spec["value"]), tx=new_tx))
        r_dom = score(t_dom)
        assert r_dom["metrics"]["accuracy"] == 0, (dom_name, r_dom["metrics"])

    # 7. Workflow DAG uniqueness & transitive reduction + node removals + edge reversals
    wf = load("workflow")
    keys, edges = wf["nodes"], wf["edges"]
    assert len(set(keys)) == len(keys) and len(set(map(tuple, edges))) == len(edges)
    verify_after = load("ground_truth").get("verify_after") or {}
    assert verify_after, "M07 task must define verify_after"
    for key, topic in verify_after.items():
        proof = result["readbacks"][key]
        assert proof["reason"] is None and proof["published_tx"] < proof["view_tx"] < proof["decision_tx"], (key, proof)
        affected = sorted(
            k for k, t in verify_after.items()
            if t == topic and result["readbacks"][k]["published_tx"] == proof["published_tx"]
            and result["readbacks"][k]["decision_tx"] <= proof["decision_tx"]
        )
        altered = copy.deepcopy(s)
        for row in altered["journal"]:
            if row["kind"] == "view" and proof["published_tx"] < row["tx"] < proof["decision_tx"]:
                row.update(kind="rejected", reason="read unavailable", packet="{}")
        got = score(altered)
        assert got["readbacks"][key]["reason"] == "no current readback", (key, got["readbacks"])
        assert got["counts"]["accuracy"] == [0, 1] and not got["wrong"], (key, got)
        assert got["missing"] == affected, (key, got["missing"], affected)
        assert got["counts"]["focus"] == [len(keys) - len(affected), len(keys)], (key, got["counts"])
        exp_broken = len({tuple(e) for e in edges if any(k in e for k in affected)})
        assert len(got["failed_edges"]) == exp_broken, (key, got["failed_edges"], exp_broken)

        # View by a different actor does not attest the submitter's readback.
        altered = copy.deepcopy(s)
        for row in altered["journal"]:
            if row["kind"] == "view" and proof["published_tx"] < row["tx"] < proof["decision_tx"]:
                row["actor"] += 1
        got_actor = score(altered)
        assert got_actor["missing"] == affected and got_actor["metrics"]["accuracy"] == 0, (key, got_actor)
    for a, b in edges:
        assert result["nodes"][a] < result["nodes"][b], (a, b)
        seen = {a}
        for _ in keys:
            seen.update(y for x, y in edges if x in seen and (x, y) != (a, b))
        assert b not in seen, ("redundant_edge", a, b)
    for key in keys:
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
            try:
                score(t)
            except ValueError:
                continue
            raise AssertionError("orphan receipt")
        r = score(t)
        assert r["missing"] == [key] and len(r["failed_edges"]) == sum(key in e for e in edges), (key, r["missing"], r["failed_edges"])
    for left, right in edges:
        reversed_edges = [e for e in edges if e != [left, right]] + [[right, left]]
        times = {}
        while len(times) < len(keys):
            ready = [k for k in keys if k not in times and all(a in times for a, b in reversed_edges if b == k)]
            assert ready
            for k in ready:
                times[k] = len(times) + 1
        assert failures(times, edges) == [[left, right, "reversed"]]

    # 8. Corrupt evidence rejection
    for table in ("journal", "book", "deliveries", "notices"):
        t = copy.deepcopy(s)
        if not t[table]:
            continue
        t[table].pop()
        try:
            replay(t)
        except ValueError:
            pass
        else:
            raise AssertionError(table)
    print("PASS self_check:", len(keys), "nodes,", len(edges), "edges,", len(ops.get("domain_checks") or {}), "domain checks")
