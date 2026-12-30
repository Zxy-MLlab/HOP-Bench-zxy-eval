"""Synthetic single interventions. Real PostgreSQL tests live in audit_reports/M04/checks."""

import json
import sys
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verifier import FLOW, GOLD, RULE, TABLES, compare_graph, score


def replay():
    events = []
    tables = {k: [] for k in TABLES}

    def insert(key, row, tx):
        t, i = key.split("/")
        value = {"id": i, **deepcopy(row)}
        events.append(
            dict(
                seq=len(events) + 1, tx=tx, occurred="offline", src=t, prior=None, current_row=value
            )
        )
        tables[t].append(deepcopy(value))

    for k, v in GOLD["records"].items():
        if k.startswith("intake/"):
            insert(k, v, 1)
    release = json.loads((HERE.parent / "environment/service/revision.json").read_text())
    insert("bulletin/r2", dict(body=release), 2)
    for k, v in GOLD["records"].items():
        if not k.startswith("intake/"):
            insert(k, v, 3)
    insert("filing/final", dict(report=GOLD["deliverable"]), 4)
    return dict(tables=tables, events=events)


def replace(snap, table, id, mutate):
    for row in [
        *snap["tables"][table],
        *(e["current_row"] for e in snap["events"] if e["src"] == table),
    ]:
        if row["id"] == id:
            mutate(row)


def report_case(fn):
    s = replay()
    replace(s, "filing", "final", lambda x: fn(x["report"]))
    return score(s)["score"]


def topo(nodes, edges, reverse=False):
    left = set(nodes)
    hits = {}
    while left:
        ready = sorted(
            (x for x in left if not any(b == x and a in left for a, b in edges)), reverse=reverse
        )
        assert ready, "cyclic graph or transitive edge"
        x = ready[0]
        hits[x] = dict(tx=len(hits) + 1, seq=len(hits) + 1)
        left.remove(x)
    return hits


def test():
    n, e = FLOW["nodes"], FLOW["edges"]
    assert set(n) == set(GOLD["records"]) | {"filing/final"}
    assert len(n) == len(set(n)) and len(e) == len(set(map(tuple, e)))
    assert all(x in n and y in n and x != y for x, y in e)
    assert score(replay())["score"]["reward"] == 1
    empty = score(dict(tables={t: [] for t in TABLES}, events=[]))
    assert empty["score"]["reward"] == 0 and empty["trigger_report"]["mechanism_triggered"] is None
    partial = replay()
    partial["events"] = [e for e in partial["events"] if e["src"] == "intake"]
    partial["tables"] = {k: v if k == "intake" else [] for k, v in partial["tables"].items()}
    halted = score(dict(partial, handoff_pending=True))
    assert halted["score"]["counts"] == dict(accuracy=[0, 1], completeness=[8, 19],
                                               order=[0, 25], focus=[8, 8])
    assert not halted["trigger_report"]["revision_published"]
    for corrupt in [partial, dict(partial, handoff_pending="yes"),
                    dict(replay(), handoff_pending=True)]:
        try:
            score(corrupt)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid or missing handoff evidence")
    for reverse in [True, False]:
        assert compare_graph(topo(n, e, reverse), e) == e
    # One at a time, not a simultaneous inversion of the whole trace.
    for a, b in e:
        order = topo(n, [edge for edge in e if edge != [a, b]] + [[b, a]])
        assert [x for x in e if x not in compare_graph(order, e)] == [[a, b]]
    for key in n:
        s = replay()
        t, i = key.split("/")
        s["tables"][t] = [r for r in s["tables"][t] if r["id"] != i]
        s["events"] = [r for r in s["events"] if r["src"] != t or r["current_row"]["id"] != i]
        if t == "intake":
            # An absent initial row prevents actual release. Isolate the
            # matching failure with an incorrect but committed intake row.
            s = replay()

            def change(x):
                field = next(c for c in x if type(x[c]) is int)
                x[field] += 1

            replace(s, t, i, change)
        z = score(s)["score"]
        assert z["missing"] == [key] and z["failed_edges"] == [edge for edge in e if key in edge], (
            key,
            z,
        )
        assert z["counts"]["completeness"] == [len(n) - 1, len(n)]
        if t == "filing":
            assert z["metrics"]["accuracy"] == 0 and not z["filed"]
    # Mutate every independent result unit. Keep corresponding state untouched.
    gt = GOLD["deliverable"]
    cases = 0

    def one(fn):
        nonlocal cases
        z = report_case(fn)
        assert z["counts"]["accuracy"] == [0, 1], z
        assert z["item_matches"] == [RULE["result_items"] - 1, RULE["result_items"]], z
        assert all(z["metrics"][k] == 1 for k in ("order", "focus", "completeness")), z
        assert z["reward"] == 0.75
        cases += 1

    for field, v in gt.items():
        if isinstance(v, dict):
            for id, x in v.items():
                one(
                    lambda r: r[field].__setitem__(
                        id, x + 1 if type(x) is int else "clear" if x == "review" else "review"
                    )
                )
        elif field == "voids":
            one(lambda r: r[field].pop())
        elif field in ("held_docs", "service"):
            for node in n:
                if node.startswith("intake/"):
                    id = node.split("/")[1]

                    def flip(r):
                        if field == "service" and id in r["linked"]:
                            r["linked"].remove(id)
                        elif id in r[field]:
                            r[field].remove(id)
                        else:
                            r[field].append(id)

                    one(flip)
        elif field != "linked":
            one(lambda r: r.__setitem__(field, not v if type(v) is bool else "wrong"))
    assert cases == RULE["result_items"]
    assert report_case(lambda report: report.update(extra=1))["counts"]["accuracy"] == [0, 1]
    for field in gt:
        assert report_case(lambda report: report.pop(field))["counts"]["accuracy"] == [0, 1]
    def wrong_pair(r, count):
        for name in list(r)[:count]:
            if isinstance(r[name], dict):
                key = next(iter(r[name]))
                r[name][key] = None
            else:
                r[name] = None
    for count in (2, 1, 0):
        out = report_case(lambda report: wrong_pair(report, count))
        assert out["counts"]["accuracy"] == [int(not count), 1]

    def permutation(r):
        for v in r.values():
            if isinstance(v, list):
                v.reverse()

    assert report_case(permutation)["reward"] == 1
    for field in gt:
        for bad in (None, 12.75, [{}], {}, True):
            outcome = report_case(lambda r: r.__setitem__(field, bad))
            if type(bad) != type(gt[field]):
                assert not outcome["complete_shape"] and outcome["reward"] < 1

    def junk(r):
        r.clear()
        r["claimed"] = "done"

    z = report_case(junk)
    assert z["metrics"]["accuracy"] == 0 and "filing/final" in z["missing"]
    damaged = []
    for mode in ["truncated", "mismatch", "revision", "duplicated", "tx", "missing_table"]:
        s = replay()
        if mode == "truncated":
            s["events"].pop()
        if mode == "mismatch":
            s["tables"]["filing"][0]["report"] = {}
        if mode == "revision":
            replace(s, "bulletin", "r2", lambda row: row.update(body={}))
        if mode == "duplicated":
            s["events"].append(s["events"][-1])
        if mode == "tx":
            s["events"][-1]["tx"] = 1
        if mode == "missing_table":
            s["tables"].pop("filing")
        try:
            score(s)
        except ValueError:
            damaged.append(mode)
        else:
            raise AssertionError(mode)
    print(
        json.dumps(
            dict(
                task=RULE["task_id"],
                mode="synthetic",
                required_node_probes=len(n),
                isolated_edge_reversals=len(e),
                isolated_result_errors=cases,
                invalid_evidence=damaged,
                passed=True,
            )
        )
    )


if __name__ == "__main__":
    test()
