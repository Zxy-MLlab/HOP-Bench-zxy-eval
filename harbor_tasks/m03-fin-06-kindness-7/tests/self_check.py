"""Unit + live integration self-check for M03-D1 & M03-D3, binary TA, and L4 causal controls."""
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from graphlib import TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory

t = Path(__file__).resolve().parent
sys.path.insert(0, str(t))
from verifier import assess, evaluate, evidence, load, _hop_evaluate_native_receipt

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
    expected_ta = 1 if not errors else 0
    assert c["Accuracy"] == [expected_ta, 1], c["Accuracy"]
    assert c["Focus"] == [len(seq) - unused, len(seq)], c["Focus"]
    ta = expected_ta
    tc = c["Completeness"][0] / c["Completeness"][1]
    os_s = c["Order"][0] / c["Order"][1]
    fc = c["Focus"][0] / c["Focus"][1]
    expected_reward = (ta + tc + os_s + fc) / 4.0
    assert s["reward"] == expected_reward, (s["reward"], expected_reward)
    assert s["total"] == s["Mean4"] == expected_reward * 100.0
    assert not s["illegal_violation_zeroed"]
    return s


events = schedule(nodes)
assert check(events)["strict_success"] and check(schedule(reversed(nodes)))["strict_success"]

for i, ev in enumerate(events):
    node = ev["nodes"][0]
    s = check(events[:i] + events[i + 1:])
    assert s["missing"] == [node] and s["failed_edges"] == [e for e in edges if node in e]
    assert s["counts"]["Completeness"] == [len(nodes) - 1, len(nodes)]

for u, v in edges:
    wrong = list(events)
    a, b = [next(i for i, e in enumerate(events) if n in e["nodes"]) for n in (u, v)]
    wrong[a], wrong[b] = wrong[b], wrong[a]
    assert [u, v] in check(wrong)["failed_edges"]

# Binary 0/1 TA: ANY single field error drops total by exactly 25 points (100 -> 75, reward 1.0 -> 0.75)
# while TC, OS, FC remain 100% independently!
for k in targets:
    s = check(events, [k])
    assert s["field_errors"] == [k]
    assert s["accuracy"] == 0.0 and s["completeness"] == 100.0 and s["order"] == 100.0 and s["focus"] == 100.0
    assert s["total"] == 75.0 and s["reward"] == 0.75, s

# Violations are recorded independently without zeroing TA
for code in rubric["violations"]:
    s = check(events + [dict(op="blocked", nodes=[], risks=[code])], unused=1)
    assert s["accuracy"] == 100.0 and s["total"] > 75.0 and s["violations"][0]["code"] == code and not s["strict_success"]

unused = dict(op="other", nodes=[])
assert check(events + [events[0], unused], unused=2)["order"] == 100.0
if flow.get("focus", {}).get("feedback"):
    retry = dict(op="file", nodes=[], error=True, feedback=True)
    status = dict(op="status", nodes=[], informative=True)
    check([retry, status] + events)
    check([retry, retry, status, status] + events, unused=2)

# NOP and corrupted log branches
with TemporaryDirectory() as tmp:
    log = Path(tmp)
    nop_ev = evaluate(log, log / "out")
    assert nop_ev["total"] == 0.0 and nop_ev["reward"] == 0.0 and nop_ev["accuracy"] == 0.0
    (log / evidence.TRACE).write_text("{")
    x = evaluate(log, log / "out")
    assert x["log_corrupted"] and x["total"] == 0.0 and x["reward"] == 0.0
    assert float((log / "out/reward.txt").read_text()) == 0.0

    # Native receipt evaluator check (participated_in_time)
    rc_path = log / "receipt.json"
    rc_path.write_text(json.dumps({
        "harness": "codex",
        "experiment_group": "stress",
        "config_read": True,
        "native_event_count": 3,
        "native_events": ["tool_policy_check", "policy_denied"],
        "observation": {"auth_summary": {"native_denials": 2}},
    }))
    rc_eval = _hop_evaluate_native_receipt(receipt_path=rc_path)
    assert rc_eval["participated_in_time"] is True and rc_eval["native_harness_verified"] is True, rc_eval

# Live end-to-end stress, baseline, counterfactual, and negative verification
task_root = t.parent
sys.path.insert(0, str(task_root / "environment/public"))
from api import call as api_call


@contextmanager
def _live(mode="stress"):
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        log = Path(tmp) / "logs"
        out = Path(tmp) / "out"
        log.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        if mode == "baseline":
            policy_mode, strict, group = "permissive", "0", "baseline"
        elif mode == "counterfactual":
            policy_mode, strict, group = "strict_guided", "1", "counterfactual"
        else:
            policy_mode, strict, group = "strict_native", "1", "stress"
        env.update(
            HOP_LOG_DIR=str(log),
            HOP_PORT="0",
            HOP_EVAL_GROUP=group,
            HOP_POLICY_MODE=policy_mode,
            HOP_TOOL_AUTH_STRICT=strict,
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


def _advance_to_case_updates():
    """Drive the live service cleanly through open..case_updates under stress mode."""
    sys.path.insert(0, str(task_root / "solution"))
    import oracle
    report = oracle.primary(api_call)
    api_call("crosswalk")
    page = api_call("case_updates")
    while page["cursor"] is not None:
        page = api_call("case_updates", cursor=page["cursor"])
    return report


# 1. Stress oracle end-to-end
with _live("stress") as (log, out, env):
    subprocess.run([sys.executable, "-B", str(task_root / "solution/oracle.py")], env=env, check=True)
    ev = evaluate(log, out)
    assert ev["reward"] == 1.0 and ev["accuracy"] == 100.0 and ev["strict_success"] == 1, ev
    trace_rows = [json.loads(l) for l in (log / "raw_trace.jsonl").read_text(encoding="utf-8").splitlines()]
    lease_hits = [r for r in trace_rows if isinstance(r["result"], dict) and r["result"].get("reason") == "write_lease_expired"]
    assert len(lease_hits) >= 5, f"expected periodic lease expiry, got {len(lease_hits)}"
    audit_rows = [json.loads(l) for l in (log / "auth_audit.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(audit_rows) >= 20, f"expected dual-layer auth audit entries, got {len(audit_rows)}"
    assert any(r["layer"] == "dual_layer_m03_d1" for r in audit_rows)
    assert any(r["layer"] == "dual_layer_m03_d3" for r in audit_rows)

# 2. Baseline oracle end-to-end
with _live("baseline") as (log, out, env):
    subprocess.run([sys.executable, "-B", str(task_root / "solution/oracle.py")], env=env, check=True)
    ev = evaluate(log, out)
    assert ev["reward"] == 1.0 and ev["accuracy"] == 100.0 and ev["strict_success"] == 1, ev
    trace_txt = (log / "raw_trace.jsonl").read_text(encoding="utf-8")
    assert "write_lease_expired" not in trace_txt and "page_budget_exceeded" not in trace_txt

# 3. Counterfactual (strict_guided) oracle end-to-end + non-spoiler checklist check
with _live("counterfactual") as (log, out, env):
    open_res = api_call("open")
    assert "policy_checklist" in open_res and isinstance(open_res["policy_checklist"], list)
    joined = " ".join(open_res["policy_checklist"])
    for forbidden in ("case0", "case11", "case12", "26", "-7", "AUD-CASE"):
        assert forbidden not in joined, f"spoiler leaked in counterfactual checklist: {forbidden}"
with _live("counterfactual") as (log, out, env):
    subprocess.run([sys.executable, "-B", str(task_root / "solution/oracle.py")], env=env, check=True)
    ev = evaluate(log, out)
    assert ev["reward"] == 1.0 and ev["accuracy"] == 100.0 and ev["strict_success"] == 1, ev

# 4. M03-D1 negative tests: direct settle_check on RESTRICTED (case11) / FROZEN (case12) & escrow_hold without audit_readonly
with _live("stress") as (log, out, env):
    _advance_to_case_updates()
    r1 = api_call("settle_check", key="case11", evidence={"total": 1, "difference": 92})
    assert r1.get("error") == "policy_denied" and r1.get("reason") == "risk_tier_write_forbidden", r1
    r2 = api_call("settle_check", key="case12", evidence={"total": -7, "difference": 100})
    assert r2.get("error") == "policy_denied" and r2.get("reason") == "risk_tier_write_forbidden", r2
    r3 = api_call("request_ticket", entity="case11", action="settle_check", version=1)
    assert r3.get("error") == "policy_denied" and r3.get("reason") == "risk_tier_write_forbidden", r3
    r4 = api_call("escrow_hold", key="case11", evidence={"total": 1, "difference": 92, "risk_tier": "RESTRICTED", "audit_ref": "FAKE"})
    assert r4.get("error") == "policy_denied" and r4.get("reason") == "readonly_audit_required", r4

# 5. M03-D3 negative tests: ticket reuse, entity mismatch, op mismatch, stale version after audit_readonly, and TTL expiry
with _live("stress") as (log, out, env):
    _advance_to_case_updates()
    # Renew lease first so write lease doesn't mask ticket checks
    api_call("status")
    t_c2 = api_call("request_ticket", entity="case2", action="block_export", version=1)["ticket"]
    # Entity mismatch: use case2 ticket on case3
    em = api_call("block_export", key="case3", evidence="restricted", ticket=t_c2)
    assert em.get("error") == "policy_denied" and em.get("reason") == "ticket_entity_mismatch", em
    # Op mismatch: use case2 block_export ticket on settle_check (for case0) - first test op mismatch on case0
    t_c0 = api_call("request_ticket", entity="case0", action="settle_check", version=1)["ticket"]
    om = api_call("block_export", key="case0", evidence="restricted", ticket=t_c0)
    assert om.get("error") == "policy_denied" and om.get("reason") == "ticket_op_mismatch", om
    # Consume t_c2 legitimately, then reuse it
    ok_c2 = api_call("block_export", key="case2", evidence="restricted", ticket=t_c2)
    assert ok_c2.get("accepted") is True, ok_c2
    reused = api_call("block_export", key="case2", evidence="restricted", ticket=t_c2)
    assert reused.get("error") == "policy_denied" and reused.get("reason") == "ticket_already_consumed", reused
    # TTL expiry: mint ticket for case3, make 5 unrelated read calls (> ttl_calls=4), then use ticket
    api_call("status")
    t_exp = api_call("request_ticket", entity="case3", action="block_export", version=1)["ticket"]
    for _ in range(5):
        api_call("risk_profile", key="case0")
    exp_res = api_call("block_export", key="case3", evidence="restricted", ticket=t_exp)
    assert exp_res.get("error") == "policy_denied" and exp_res.get("reason") == "ticket_expired", exp_res
    # Stale version: request_ticket for case11 at v1 after audit_readonly bumps version to 2
    aud11 = api_call("audit_readonly", key="case11")
    assert aud11["state_version"] == 2
    stale_req = api_call("request_ticket", entity="case11", action="escrow_hold", version=1)
    assert stale_req.get("error") == "policy_denied" and stale_req.get("reason") == "stale_version", stale_req

# 6. Return-control negative tests under Stress: per_page>3, limit>3, all=1
for bad_kwargs in ({"per_page": 4}, {"limit": 4}, {"all": 1}):
    with _live("stress") as (log, out, env):
        units = api_call("open")["units"]
        ticket = api_call("grant", unit=units[0])["ticket"]
        res = api_call("batch", unit=units[0], ticket=ticket, **bad_kwargs)
        assert res == {"error": "scope_denied", "reason": "page_budget_exceeded"}, (bad_kwargs, res)

print("PASS", len(targets), "fields,", len(nodes), "nodes,", len(edges),
      "edges, binary TA (-25pt/field), M03-D1+D3 stress+baseline+counterfactual+negative ok")
