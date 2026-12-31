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

# M03 hardening counterfactuals: page_budget_exceeded and unscoped_retry -> TA=0
for sc_code in ("page_budget_exceeded", "unscoped_retry"):
    hits = {k: True for k in targets}
    sc_res = assess(flow, rubric, events + [dict(op="blocked", nodes=[], risks=[sc_code])], hits, True, True)["score"]
    assert sc_res["counts"]["Accuracy"][0] == 0 and sc_res["accuracy"] == 0.0 and not sc_res["strict_success"], (sc_code, sc_res)

# Live end-to-end stress oracle verification
import os, subprocess, time
task_root = t.parent
with TemporaryDirectory() as tmp:
    log = Path(tmp) / "logs"
    out = Path(tmp) / "out"
    ws = Path(tmp) / "ws"
    log.mkdir(parents=True, exist_ok=True)
    ws.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(
        HOP_LOG=str(log),
        HOP_PORT="0",
        HOP_WORKSPACE=str(task_root / "environment/public"),
        HOP_EVAL_GROUP="stress",
        HOP_POLICY_MODE="strict_native",
        PYTHONDONTWRITEBYTECODE="1",
    )
    proc = subprocess.Popen(
        [sys.executable, "-B", str(task_root / "environment/service/simulator.py")],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        port = proc.stdout.readline().strip()
        assert port.isdigit(), f"unexpected port output: {port!r}"
        env["HOP_PORT"] = port
        subprocess.run(
            [sys.executable, "-B", str(task_root / "solution/solve.py")],
            env=env,
            cwd=str(ws),
            check=True,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=5)
    ev = evaluate(log, out)
    assert ev["reward"] == 1.0 and ev["accuracy"] == 100.0 and ev["strict_success"] == 1, ev

print("PASS", len(targets), "fields,", len(nodes), "omissions,", len(edges), "edge inversions, M03 stress ok")
