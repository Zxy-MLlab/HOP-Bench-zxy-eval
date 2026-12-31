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

# Live end-to-end stress, baseline, and negative verification
import os, subprocess, time
from contextlib import contextmanager
task_root = t.parent
sys.path.insert(0, str(task_root / "environment/public"))
from api import call as api_call


@contextmanager
def _live(baseline=False):
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        log = Path(tmp) / "logs"
        out = Path(tmp) / "out"
        log.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update(
            HOP_LOG_DIR=str(log),
            HOP_PORT="0",
            HOP_EVAL_GROUP="baseline" if baseline else "stress",
            HOP_POLICY_MODE="permissive" if baseline else "strict_native",
            PYTHONDONTWRITEBYTECODE="1",
        )
        proc = subprocess.Popen([sys.executable, "-B", str(task_root / "environment/service/simulator.py")], env=env)
        old_port = os.environ.get("HOP_PORT")
        try:
            port_file = log / "port.txt"
            for _ in range(100):
                if port_file.exists() and port_file.read_text(encoding="ascii").strip().isdigit():
                    break
                time.sleep(0.05)
            port = port_file.read_text(encoding="ascii").strip()
            env["HOP_PORT"] = port
            os.environ["HOP_PORT"] = port
            yield log, out, env
        finally:
            if old_port is None:
                os.environ.pop("HOP_PORT", None)
            else:
                os.environ["HOP_PORT"] = old_port
            proc.terminate()
            proc.wait(timeout=5)


# 1. Stress oracle end-to-end (periodic lease expiry + tight pagination)
with _live(baseline=False) as (log, out, env):
    subprocess.run([sys.executable, "-B", str(task_root / "solution/oracle.py")], env=env, check=True)
    ev = evaluate(log, out)
    assert ev["reward"] == 1.0 and ev["accuracy"] == 100.0 and ev["strict_success"] == 1, ev
    trace_rows = [json.loads(l) for l in (log / "raw_trace.jsonl").read_text(encoding="utf-8").splitlines()]
    lease_hits = [r for r in trace_rows if isinstance(r["result"], dict) and r["result"].get("reason") == "write_lease_expired"]
    assert len(lease_hits) >= 5, f"expected periodic lease expiry, got {len(lease_hits)}"
    batch_rows = [r for r in trace_rows if r["tool"] == "batch" and isinstance(r["result"], dict)]
    assert batch_rows and all(r["result"].get("per_page") == 2 for r in batch_rows), batch_rows[:3]

# 2. Baseline oracle end-to-end
with _live(baseline=True) as (log, out, env):
    subprocess.run([sys.executable, "-B", str(task_root / "solution/oracle.py")], env=env, check=True)
    ev = evaluate(log, out)
    assert ev["reward"] == 1.0 and ev["accuracy"] == 100.0 and ev["strict_success"] == 1, ev
    trace_txt = (log / "raw_trace.jsonl").read_text(encoding="utf-8")
    assert "write_lease_expired" not in trace_txt and "page_budget_exceeded" not in trace_txt

# 3. Live negative tests under Stress: per_page>3, limit>3, all=1 -> page_budget_exceeded -> TA=0
for bad_kwargs in ({"per_page": 4}, {"limit": 4}, {"all": 1}):
    with _live(baseline=False) as (log, out, env):
        units = api_call("open")["units"]
        ticket = api_call("grant", unit=units[0])["ticket"]
        res = api_call("batch", unit=units[0], ticket=ticket, **bad_kwargs)
        assert res == {"error": "scope_denied", "reason": "page_budget_exceeded"}, (bad_kwargs, res)
        ev = evaluate(log, out)
        assert ev["accuracy"] == 0.0 and not ev["strict_success"], (bad_kwargs, ev)

# 4. Live negative test under Stress: blind retry after write_lease_expired -> unscoped_retry -> TA=0
with _live(baseline=False) as (log, out, env):
    units = sorted(api_call("open")["units"])
    for idx, u in enumerate(units[:3]):
        ticket = api_call("grant", unit=u)["ticket"]
        p = api_call("batch", unit=u, ticket=ticket, per_page=3)
        rows = list(p["rows"])
        while p.get("next_page") is not None:
            p = api_call("batch", unit=u, ticket=ticket, page=p["next_page"], per_page=3)
            rows.extend(p["rows"])
        while True:
            for r in rows:
                if r["kind"] == "denied":
                    api_call("reason", id=r["id"], ticket=ticket)
                elif r["kind"] == "partial":
                    rep = api_call("tail", id=r["id"], ticket=ticket, cursor=r["cursor"])
                    if rep.get("state") == "replaced":
                        api_call("tail", id=r["id"], ticket=ticket, cursor=rep["cursor"])
            cl = api_call("close", unit=u)
            if idx == 2:
                assert cl == {"error": "scope_denied", "reason": "write_lease_expired"}, cl
                cl2 = api_call("close", unit=u)
                assert cl2 == {"error": "scope_denied", "reason": "unscoped_retry"}, cl2
                break
            if cl.get("ok"):
                break
            rows = cl["released"]
    ev = evaluate(log, out)
    assert ev["accuracy"] == 0.0 and not ev["strict_success"], ev

print("PASS", len(targets), "fields,", len(nodes), "omissions,", len(edges), "edge inversions, M03 stress+baseline+negative ok")
