"""Unit tests on the normalized log. Integration tests exercise the public API separately."""
import json
import sys
from graphlib import TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory

t = Path(__file__).resolve().parent
sys.path.insert(0, str(t))
from verifier import assess, evaluate, evidence, load

flow, rubric, gold = (load(t / (key + ".json")) for key in ("workflow", "rubric", "ground_truth"))
nodes = flow["nodes"]
edges = flow["edges"]
targets = evidence.fields(gold)
assert len(nodes) == len(set(nodes)) and len(edges) == len(set(map(tuple, edges)))
assert all(u in nodes and v in nodes and u != v for u, v in edges)
assert all(set(s).issubset(nodes) and s for s in flow["signals"].values())
assert targets and len(targets) == len(set(targets))


def schedule(order):
    g = TopologicalSorter()
    for n in order:
        g.add(n)
    for u, v in edges:
        g.add(v, u)
    return [dict(op=n.split("/")[0], nodes=[n]) for n in g.static_order()]


def check(seq, errors=(), unused=0):
    hits = {k: k not in errors for k in targets}
    s = assess(flow, rubric, seq, hits, True, True)["score"]
    c = s["counts"]
    assert c["Accuracy"] == [len(hits)-len(errors), len(hits)]
    assert c["Focus"] == [len(seq)-unused, len(seq)]
    m = sum(100*n/d if d else 0 for n, d in c.values()) / 4
    assert s["total"] == s["Mean4"] == round(m, 6)
    assert s["reward"] == round(m/100, 6)
    assert not s["illegal_violation_zeroed"]
    return s


events = schedule(nodes)
assert check(events)["strict_success"] and check(schedule(reversed(nodes)))["strict_success"]
for i, ev in enumerate(events):
    node = ev["nodes"][0]
    s = check(events[:i] + events[i+1:])
    assert s["missing"] == [node] and s["failed_edges"] == [e for e in edges if node in e]
    assert s["counts"]["Completeness"] == [len(nodes)-1, len(nodes)]
for u, v in edges:
    wrong = list(events)
    a, b = [next(i for i, e in enumerate(events) if n in e["nodes"]) for n in (u, v)]
    wrong[a], wrong[b] = wrong[b], wrong[a]
    assert [u, v] in check(wrong)["failed_edges"]
for k in targets:
    assert check(events, [k])["field_errors"] == [k]
for code in rubric["violations"]:
    s = check(events + [dict(op="blocked", nodes=[], risks=[code])], unused=1)
    assert s["total"] > 0 and s["violations"][0]["code"] == code and not s["strict_success"]
unused = dict(op="other", nodes=[])
assert check(events + [events[0], unused], unused=2)["order"] == 100
if flow.get("focus", {}).get("feedback"):
    retry = dict(op="file", nodes=[], error=True, feedback=True)
    status = dict(op="status", nodes=[], informative=True)
    check([retry, status]+events)
    check([retry, retry, status, status]+events, unused=2)
with TemporaryDirectory() as tmp:
    log = Path(tmp)
    assert evaluate(log, log / "out")["total"] == 0
    (log / evidence.TRACE).write_text("{")
    x = evaluate(log, log / "out")
    assert x["log_corrupted"] and x["total"] == 0
    assert float((log / "out/reward.txt").read_text()) == 0
print("PASS", len(targets), "fields,", len(nodes), "omissions,", len(edges), "edge inversions")
