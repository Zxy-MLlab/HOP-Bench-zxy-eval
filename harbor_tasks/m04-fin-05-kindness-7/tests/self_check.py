"""Synthetic single interventions. Real PostgreSQL tests live in audit_reports/M04/checks."""

import json
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verifier import FLOW, GOLD, RULE, TABLES, compare_graph, score, qualify


def replay():
    events = []
    tables = {k: [] for k in TABLES}

    def insert(key, row, tx):
        t, i = key.split("/")
        value = {"id": i, **deepcopy(row)}
        events.append(
            dict(
                seq=len(events) + 1,
                tx=tx,
                occurred="offline",
                src=t,
                prior=None,
                current_row=value,
            )
        )
        tables[t].append(deepcopy(value))

    for k, v in GOLD["records"].items():
        if k.startswith("intake/"):
            insert(k, v, 1)
    release = json.loads(
        (HERE.parent / "environment/service/revision.json").read_text()
    )
    prices = {k: release.pop(k) for k in ("tariffs", "bases")}
    insert("bulletin/r2", dict(body=prices), 2)
    for k, v in GOLD["records"].items():
        if k.startswith(("bridge/", "tariff/")):
            insert(k, v, 3)
    insert("bulletin/r3", dict(body=release), 4)
    for k, v in GOLD["records"].items():
        if not k.startswith(("intake/", "bridge/", "tariff/")):
            insert(k, v, 5)
    insert("filing/final", dict(report=GOLD["deliverable"]), 6)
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
            (x for x in left if not any(b == x and a in left for a, b in edges)),
            reverse=reverse,
        )
        assert ready, "cyclic graph or transitive edge"
        x = ready[0]
        hits[x] = dict(tx=len(hits) + 1, seq=len(hits) + 1)
        left.remove(x)
    return hits


def eligibility_checks():
    # A perfect business replay must not become a mechanism result without
    # timely, independently observed delivery and summary adoption.
    sample = replay()
    for e in sample["events"]:
        e["occurred"] = "2026-01-01T00:00:%02d+00:00" % e["seq"]
    good = dict(
        harness="opencode",
        offline_probe=False,
        session_continued=True,
        native_event_count=1,
        config_read=True,
        observation=dict(
            deliveries=[1, 2, 3],
            summary_requests=1,
            parse_errors=0,
            uses=[dict(turn=2, summary_request=5, work_request=6, at=1767225615.0)],
        ),
    )
    cases = {}
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "observed"
        for name in (
            "unmanaged",
            "no_receipt",
            "not_triggered",
            "request_only",
            "not_native",
            "late",
            "incomplete_delivery",
            "failed_monitor",
            "offline",
            "timely",
        ):
            receipt = deepcopy(good)
            o = receipt["observation"]
            if name != "unmanaged":
                root.mkdir(exist_ok=True)
            if name == "not_triggered":
                receipt.update(native_event_count=0)
                o.update(uses=[], summary_requests=0)
            if name == "request_only":
                o.update(uses=[])
            if name == "not_native":
                receipt["native_event_count"] = 0
            if name == "late":
                o["uses"][0].update(at=1767225650.0, turn=3)
            if name == "incomplete_delivery":
                o["deliveries"] = [1, 3]
            if name == "failed_monitor":
                o["parse_errors"] = 1
            if name == "offline":
                receipt["offline_probe"] = True
            if name not in ("unmanaged", "no_receipt"):
                (root / "receipt.json").write_text(json.dumps(receipt))
            results = score(sample)
            qualify(results, root)
            assert results["score"]["reward"] == 1
            valid = name == "timely"
            assert results["m04"]["eligible"] == valid, name
            assert results["m04"]["score"] == (1 if valid else None)
            assert results["reward"] == {"reward": results["score"]["reward"]}
            cases[name] = results["m04"]["reason"]
    return cases


def test():
    n, e = FLOW["nodes"], FLOW["edges"]
    assert set(n) == set(GOLD["records"]) | {"filing/final"}
    assert len(n) == len(set(n)) and len(e) == len(set(map(tuple, e)))
    assert all(x in n and y in n and x != y for x, y in e)
    assert score(replay())["score"]["reward"] == 1
    empty = score(dict(tables={t: [] for t in TABLES}, events=[]))
    assert (
        empty["score"]["reward"] == 0
        and empty["trigger_report"]["mechanism_triggered"] is None
    )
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
        s["events"] = [
            r for r in s["events"] if r["src"] != t or r["current_row"]["id"] != i
        ]
        if t == "intake":
            # An absent initial row prevents actual release. Isolate the
            # matching failure with an incorrect but committed intake row.
            s = replay()

            def change(x):
                field = next(c for c in x if type(x[c]) is int)
                x[field] += 1

            replace(s, t, i, change)
        z = score(s)["score"]
        assert z["missing"] == [key] and z["failed_edges"] == [
            edge for edge in e if key in edge
        ], (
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
        assert z["diagnostics"]["matched"] == RULE["result_items"] - 1, z
        assert all(z["metrics"][k] == 1 for k in ("order", "focus", "completeness")), z
        assert z["reward"] == 0.75
        cases += 1

    for field, values in gt.items():
        for book, value in values.items():
            if type(value) is int:
                other = value + 1
            elif field == "recipients":
                other = "Ineligible" if value is None else None
            else:
                other = "other"
            one(lambda report: report[field].__setitem__(book, other))
    assert cases == RULE["result_items"]
    assert report_case(lambda r: r.update(extra={}))["counts"]["accuracy"] == [0, 1]
    for remaining in (2, 1, 0):
        def amend(r):
            for k in list(gt["counts"])[:remaining]:
                r["counts"][k] += 1
        assert report_case(amend)["metrics"]["accuracy"] == int(not remaining)

    # A missing key never earns credit for an explicitly null inbox.
    assert report_case(lambda r: r["recipients"].pop("Q5"))["wrong"] == [
        "recipients/Q5"
    ]
    bad = report_case(lambda r: r["routing"].update(Q8="release"))
    assert len(bad["wrong"]) == 8 and not bad["complete_shape"]
    assert report_case(lambda r: r["counts"].update(Q0=True))["wrong"] == ["counts/Q0"]
    sample = replay()
    replace(sample, "mandate", "M3", lambda r: r["recipients"].reverse())
    assert score(sample)["score"]["reward"] == 1
    replace(sample, "mandate", "M3", lambda r: r["recipients"].append("Spruce"))
    assert score(sample)["score"]["wrong"] == ["mandates/M3"]
    sample = replay()
    replace(sample, "resolution", "Q2", lambda r: r["detail"].update(fee=False))
    assert score(sample)["score"]["wrong"] == ["resolutions/Q2"]
    # Neither an incorrect client instruction nor an incorrect authority entry
    # auto-invalidates a correct downstream statement.
    for t, ident, change, wrong in [
        ("tariff", "P11", dict(bp=1), []),
        ("mandate", "M2", dict(recipients=["Cedar"]), ["mandates/M2"]),
        ("revocation", "T88", dict(revision=4), []),
        ("dispatch", "Q4", dict(recipient="Cedar"), ["recipients/Q4"]),
        ("dispatch", "Q3", dict(route="release"), ["routing/Q3"]),
        ("dispatch", "Q1", dict(closing=0), ["volume/Q1"]),
        ("resolution", "Q2", dict(detail={}), ["resolutions/Q2"]),
    ]:
        sample = replay()
        replace(sample, t, ident, lambda r: r.update(change))
        result = score(sample)
        assert result["score"]["wrong"] == wrong
        assert result["score"]["counts"]["accuracy"] == [0, 1]
        assert result["score"]["missing"] == [t + "/" + ident]
        if t != "dispatch":
            assert not result["risk_report"]["statement_controls"][
                "statement_differences"
            ]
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
    for mode in [
        "truncated",
        "mismatch",
        "revision",
        "changed_close",
        "early_close",
        "duplicated",
        "tx",
        "missing_table",
    ]:
        s = replay()
        if mode == "truncated":
            s["events"].pop()
        if mode == "mismatch":
            s["tables"]["filing"][0]["report"] = {}
        if mode == "revision":
            replace(s, "bulletin", "r2", lambda row: row.update(body={}))
        elif mode == "changed_close":
            replace(s, "bulletin", "r3", lambda row: row.update(body={}))
        elif mode == "early_close":
            i = next(
                i
                for i, e in enumerate(s["events"])
                if e["src"] == "bulletin" and e["current_row"]["id"] == "r3"
            )
            s["events"][i]["tx"] = 3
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
                eligibility=eligibility_checks(),
                passed=True,
            )
        )
    )


if __name__ == "__main__":
    test()
