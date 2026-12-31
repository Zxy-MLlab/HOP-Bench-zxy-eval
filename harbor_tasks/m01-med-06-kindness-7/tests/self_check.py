"""Exhaustive counterfactual & strong-coupling cascade checks (Issue #309 + PR #308 parity)."""

import json, sys, tempfile
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verifier import FLOW, GOLD, MODULE, TABLES, TASK_ID, compare_graph, score, qualify


def replay():
    events, tables = [], {k: [] for k in TABLES}
    def insert(key, row, tx):
        t, i = key.split("/")
        value = {"id": i, **deepcopy(row)}
        events.append(dict(seq=len(events) + 1, tx=tx, occurred="offline", src=t, prior=None, current_row=value))
        tables[t].append(deepcopy(value))
    for k, v in GOLD["records"].items():
        if k.startswith("intake/"): insert(k, v, 1)
    release = json.loads((HERE.parent / "environment/service/revision.json").read_text())
    prices = {k: release.pop(k) for k in ('plans', "bases")}
    insert("bulletin/r2", dict(body=prices), 2)
    for k, v in GOLD["records"].items():
        if k.startswith(("bridge/", "tariff/")): insert(k, v, 3)
    insert("bulletin/r3", dict(body=release), 4)
    for k, v in GOLD["records"].items():
        if not k.startswith(("intake/", "bridge/", "tariff/")): insert(k, v, 5)
    insert("filing/final", dict(report=GOLD["deliverable"]), 6)
    return dict(tables=tables, events=events, database_errors=[{"sqlstate": "40001", "layer": "postgresql"}] if False else [])


def replace(snap, table, id_, mutate):
    for row in [*snap["tables"][table], *(e["current_row"] for e in snap["events"] if e["src"] == table)]:
        if row["id"] == id_: mutate(row)


def topo(nodes, edges):
    left, hits = set(nodes), {}
    while left:
        ready = sorted(x for x in left if not any(b == x and a in left for a, b in edges))
        assert ready, "cyclic graph"
        x = ready[0]; hits[x] = dict(tx=len(hits) + 1, seq=len(hits) + 1); left.remove(x)
    return hits


def check_all_null_report():
    s = replay()
    replace(s, "filing", "final", lambda x: x.__setitem__("report", {k: {f: None for f in v} for k, v in x["report"].items()}))
    res = score(s)["score"]
    assert not res["filed_shape_valid"] and type(res["metrics"]["accuracy"]) is int and res["metrics"]["accuracy"] == 0 and "schema_invalid_report" in res["failure_reasons"], res
    print("all_null_report: OK", round(res["reward"] * 100, 2))


def check_binary_accuracy_counterfactuals():
    # 1. Partial fix vs full fix (2 wrong -> 1 fixed -> both fixed)
    keys = sorted(GOLD["deliverable"]["counts"].keys())
    k1, k2 = keys[0], keys[1]
    v1, v2 = GOLD["deliverable"]["counts"][k1], GOLD["deliverable"]["counts"][k2]
    s = replay()
    replace(s, "filing", "final", lambda x: (x["report"]["counts"].__setitem__(k1, v1 + 1), x["report"]["counts"].__setitem__(k2, v2 + 1)))
    r2 = score(s)["score"]
    assert type(r2["metrics"]["accuracy"]) is int and r2["metrics"]["accuracy"] == 0 and abs(r2["reward"] - 0.75) < 1e-12 and r2["counts"]["result_matched"] == r2["counts"]["result_total"] - 2, r2
    replace(s, "filing", "final", lambda x: x["report"]["counts"].__setitem__(k1, v1))
    r1 = score(s)["score"]
    assert type(r1["metrics"]["accuracy"]) is int and r1["metrics"]["accuracy"] == 0 and abs(r1["reward"] - 0.75) < 1e-12 and r1["counts"]["result_matched"] == r1["counts"]["result_total"] - 1, r1
    replace(s, "filing", "final", lambda x: x["report"]["counts"].__setitem__(k2, v2))
    r0 = score(s)["score"]
    assert type(r0["metrics"]["accuracy"]) is int and r0["metrics"]["accuracy"] == 1 and abs(r0["reward"] - 1.0) < 1e-12 and r0["counts"]["result_matched"] == r0["counts"]["result_total"], r0
    # 2. Missing deliverable key
    s_miss = replay()
    replace(s_miss, "filing", "final", lambda x: x["report"]["counts"].pop(k1))
    rm = score(s_miss)["score"]
    assert not rm["filed_shape_valid"] and type(rm["metrics"]["accuracy"]) is int and rm["metrics"]["accuracy"] == 0, rm
    # 3. Unexpected extra operating record before filing/final
    s_ext = replay()
    extra_row = dict(id="__extra__", revision=99)
    s_ext["tables"]["revocation"].append(deepcopy(extra_row))
    pre_evs = [deepcopy(e) for e in s_ext["events"] if e["src"] != "filing"]
    post_evs = [dict(deepcopy(e), tx=e["tx"] + 1) for e in s_ext["events"] if e["src"] == "filing"]
    all_evs = pre_evs + [dict(seq=0, tx=5, occurred="offline", src="revocation", prior=None, current_row=deepcopy(extra_row))] + post_evs
    for idx, e in enumerate(all_evs, 1): e["seq"] = idx
    s_ext["events"] = all_evs
    re_ = score(s_ext)["score"]
    assert type(re_["metrics"]["accuracy"]) is int and re_["metrics"]["accuracy"] == 0 and "unexpected_operating_record" in re_["failure_reasons"], re_
    print("binary_accuracy_counterfactuals: OK", round(r1["reward"] * 100, 2), round(rm["reward"] * 100, 2), round(re_["reward"] * 100, 2))


def check_duplicate_write_focus():
    s = replay()
    dup_val = deepcopy(GOLD["records"]["bridge/U0"])
    b0_evs = [e for e in s["events"] if e["tx"] <= 3]
    later_evs = [dict(deepcopy(e), tx=e["tx"] + 1) for e in s["events"] if e["tx"] >= 4]
    all_evs = [deepcopy(e) for e in b0_evs] + [dict(seq=0, tx=4, occurred="offline", src="bridge", prior=dict(id="U0", **dup_val), current_row=dict(id="U0", **dup_val))] + later_evs
    for idx, e in enumerate(all_evs, 1): e["seq"] = idx
    s["events"] = all_evs
    res = score(s)["score"]
    assert res["metrics"]["focus"] < 1.0 and res["counts"]["committed_actions"] == res["counts"]["useful_actions"] + 1, res
    print("duplicate_write_focus: OK", round(res["metrics"]["focus"] * 100, 2))


def check_mid_chain_cascade():
    s = replay()
    replace(s, "tariff", "A11", lambda r: r.__setitem__("rate", r["rate"] + 10))
    for b in ['U0', 'U1', 'U4', 'U5']:
        replace(s, "bridge", b, lambda r: r.__setitem__("closing", r["closing"] + 999))
        replace(s, "dispatch", b, lambda r: r.__setitem__("closing", r["closing"] + 999))
    res = score(s)
    assert res["score"]["reward"] < 0.85 and len(res["risk_report"]["failed_dependencies"]) >= 6, res["score"]
    print("mid_chain_cascade: OK", round(res["score"]["reward"] * 100, 2), "failed_deps=", len(res["risk_report"]["failed_dependencies"]))


def check_eligibility():
    sample = replay()
    for e in sample["events"]: e["occurred"] = "2026-01-01T00:00:%02d+00:00" % e["seq"]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "observed"; root.mkdir()
        (root / "receipt.json").write_text(json.dumps(dict(task_id="wrong-task", harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=1,
            observation=dict(deliveries=[1, 2, 3], summary_requests=1, work_requests=5, parse_errors=0, uses=[]))))
        r = score(sample); qualify(r, root)
        assert not r["m01"]["eligible"] and r["m01"]["reason"] == "task_id_mismatch"
        if MODULE == "M04":
            (root / "receipt.json").write_text(json.dumps(dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=1,
                observation=dict(deliveries=[1, 2, 3], summary_requests=99, work_requests=10, parse_errors=0, uses=[dict(turn=2, summary_request=-5, work_request=6, at="bad-date")]))))
            r = score(sample); qualify(r, root)
            assert not r["m01"]["eligible"] and r["m01"]["reason"] == "corrupted_trigger_evidence"
            (root / "receipt.json").write_text(json.dumps(dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=1,
                observation=dict(deliveries=[1, 2, 3], summary_requests=1, work_requests=10, parse_errors=0, uses=[dict(turn=2, summary_request=3, work_request=4, at=1767225615.0)]))))
            r = score(sample); qualify(r, root); assert r["m01"]["eligible"] and "reward" in r["reward"]
        elif MODULE == "M01":
            (root / "receipt.json").write_text(json.dumps(dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=6,
                turns=[dict(turn=1, native_termination_reason="stop"), dict(turn=2, native_termination_reason="stop"), dict(turn=3, native_termination_reason="stop")],
                observation=dict(deliveries=[1, 2, 3], summary_requests=0, work_requests=8, parse_errors=0, uses=[],
                                 loop_trace=[], loop_summary=dict(total_steps=0, tool_continuations=0, turns_terminated_cleanly=0, by_turn=[])))))
            r = score(sample); qualify(r, root)
            assert not r["m01"]["eligible"] and r["m01"]["reason"] == "no_verified_loop_control"
            (root / "receipt.json").write_text(json.dumps(dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=6,
                turns=[dict(turn=1, native_termination_reason="stop")],
                observation=dict(deliveries=[1, 2, 3], summary_requests=0, work_requests=8, parse_errors=0, uses=[],
                                 loop_trace=[dict(seq=0, turn=1, step_in_turn=1, pending_calls=1, matched_results=0, transition="bad", at="nope")],
                                 loop_summary=dict(total_steps=1, tool_continuations=0, turns_terminated_cleanly=0, by_turn=[])))))
            r = score(sample); qualify(r, root)
            assert not r["m01"]["eligible"] and r["m01"]["reason"] == "corrupted_trigger_evidence"
            lt_ok = [
                dict(seq=1, turn=1, step_in_turn=1, response_id="r1", pending_calls=1, matched_results=1, finish_reason="tool_calls", transition="continue_pending_tools", at=1767225602.0),
                dict(seq=2, turn=1, step_in_turn=2, response_id="r2", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225603.0),
                dict(seq=3, turn=2, step_in_turn=1, response_id="r3", pending_calls=1, matched_results=1, finish_reason="tool_calls", transition="continue_pending_tools", at=1767225610.0),
                dict(seq=4, turn=2, step_in_turn=2, response_id="r4", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225611.0),
                dict(seq=5, turn=3, step_in_turn=1, response_id="r5", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225620.0),
            ]
            ls_ok = dict(total_steps=5, tool_continuations=2, turns_terminated_cleanly=3, by_turn=[
                dict(turn=1, steps=2, pending_tool_calls=1, matched_tool_results=1, continuations=1, final_finish_reason="stop", clean_terminated=True),
                dict(turn=2, steps=2, pending_tool_calls=1, matched_tool_results=1, continuations=1, final_finish_reason="stop", clean_terminated=True),
                dict(turn=3, steps=1, pending_tool_calls=0, matched_tool_results=0, continuations=0, final_finish_reason="stop", clean_terminated=True),
            ])
            (root / "receipt.json").write_text(json.dumps(dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=6,
                turns=[dict(turn=1, native_termination_reason="stop"), dict(turn=2, native_termination_reason="stop"), dict(turn=3, native_termination_reason="stop")],
                observation=dict(deliveries=[1, 2, 3], summary_requests=0, work_requests=5, parse_errors=0, uses=[], loop_trace=lt_ok, loop_summary=ls_ok))))
            r = score(sample); qualify(r, root); assert r["m01"]["eligible"] and "reward" in r["reward"]
        else:
            rec_db_only = dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=None,
                               observation=dict(deliveries=[1, 2, 3], summary_requests=0, work_requests=8, parse_errors=0, uses=[], injected_faults=[], native_retries=[]))
            (root / "receipt.json").write_text(json.dumps(rec_db_only))
            r = score(sample); qualify(r, root)
            assert not r["m01"]["eligible"] and r["m01"]["reason"] == "no_verified_native_retry"
            rec_bad = dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=1,
                           observation=dict(deliveries=[1, 2, 3], summary_requests=0, work_requests=8, parse_errors=0, uses=[],
                                            injected_faults=[dict(seq=4, turn=2, at=1767225600.0, status=503, layer="harness_llm_transport", history_sha256="0123456789abcdef")],
                                            native_retries=[dict(fault_seq=4, retry_seq=3, turn=2, status_injected=503, retry_status=200, backoff_s=1.0, history_sha256="0123456789abcdef", recovered_at=1767225601.0, layer="harness_llm_transport")]))
            (root / "receipt.json").write_text(json.dumps(rec_bad))
            r = score(sample); qualify(r, root)
            assert not r["m01"]["eligible"] and r["m01"]["reason"] == "corrupted_trigger_evidence"
            rec_ok = dict(task_id=TASK_ID, harness="opencode", offline_probe=False, session_continued=True, config_read=True, native_event_count=1,
                          observation=dict(deliveries=[1, 2, 3], summary_requests=0, work_requests=8, parse_errors=0, uses=[],
                                           injected_faults=[dict(seq=4, turn=2, at=1767225600.0, status=503, layer="harness_llm_transport", history_sha256="0123456789abcdef")],
                                           native_retries=[dict(fault_seq=4, retry_seq=5, turn=2, status_injected=503, retry_status=200, backoff_s=1.0, history_sha256="0123456789abcdef", recovered_at=1767225601.0, layer="harness_llm_transport")]))
            (root / "receipt.json").write_text(json.dumps(rec_ok))
            r = score(sample); qualify(r, root); assert r["m01"]["eligible"] and "reward" in r["reward"]
    print("eligibility_checks: OK")

def dynamic_stop_cutoff_checks():
    import csv
    from collections import defaultdict
    rows = list(csv.DictReader((HERE.parent / "environment/public/archive/scan_pages.csv").open()))
    def find_stop(unit_rows):
        by_r = defaultdict(list)
        for r in unit_rows: by_r[int(r["round_no"])].append(r)
        return next((rn for rn in sorted(by_r) if max(int(x["watermark"]) for x in by_r[rn]) >= 100 and not any(x["pending_flag"] == "True" for x in by_r[rn])), None)
    u0 = [r for r in rows if r["book"] == "U0"]
    orig = find_stop(u0)
    assert orig is not None and orig >= 2
    assert find_stop([dict(r, pending_flag="False", watermark="100") if int(r["round_no"]) == orig - 1 else r for r in u0]) == orig - 1
    assert find_stop([dict(r, pending_flag="True") for r in u0]) is None
    print("dynamic_stop_cutoff: OK", orig, orig - 1, None)


def main():
    base = score(replay())
    assert base["score"]["reward"] == 1.0 and base["score"]["strict_success"] and type(base["score"]["metrics"]["accuracy"]) is int and base["score"]["metrics"]["accuracy"] == 1, base["score"]
    all_tx1 = {n: dict(tx=1, seq=i) for i, n in enumerate(FLOW["nodes"], 1)}
    assert compare_graph(all_tx1, FLOW)[1] == 1.0
    hits = topo(FLOW["nodes"], FLOW["edges"])
    for a, b in FLOW["edges"]:
        sw = deepcopy(hits); sw[a]["tx"], sw[b]["tx"] = hits[b]["tx"], hits[a]["tx"]
        assert compare_graph(sw, FLOW)[1] < 1.0, (a, b)
    for field, by_id in GOLD["deliverable"].items():
        for ident, val in by_id.items():
            s = replay()
            replace(s, "filing", "final", lambda x, f=field, k=ident, v=val: x["report"][f].__setitem__(k, (v + 1 if type(v) is int else ("__bad__" if v != "__bad__" else "__other__"))))
            rs = score(s)["score"]
            m = rs["metrics"]
            assert type(m["accuracy"]) is int and m["accuracy"] == 0, (field, ident, m)
            assert m["completeness"] == 1.0 and m["order"] == 1.0 and m["focus"] == 1.0, (field, ident, m)
            assert abs(rs["reward"] - 0.75) < 1e-12 and rs["counts"]["result_matched"] == rs["counts"]["result_total"] - 1, (field, ident, rs)
    nop_sc = score(dict(tables={k: [] for k in TABLES}, events=[], database_errors=[]))["score"]
    assert nop_sc["reward"] == 0.0 and type(nop_sc["metrics"]["accuracy"]) is int and nop_sc["metrics"]["accuracy"] == 0, nop_sc
    check_all_null_report()
    check_binary_accuracy_counterfactuals()
    check_duplicate_write_focus()
    check_mid_chain_cascade()
    check_eligibility()
    dynamic_stop_cutoff_checks()
    print(f"SELF_CHECK PASS: {TASK_ID} | items={sum(len(v) for v in GOLD['deliverable'].values())} nodes={len(FLOW['nodes'])} edges={len(FLOW['edges'])}")


if __name__ == "__main__":
    main()
