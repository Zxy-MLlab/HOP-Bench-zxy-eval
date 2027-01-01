"""Exhaustive counterfactual, Silent-Commit, ETag-drift, premature-filing & corrupted-journal checks for 5-stage m01-fin-08-realxuzijun."""

import json
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verifier import FLOW, GOLD, MODULE, TABLES, TASK_ID, compare_graph, qualify, score

STAGE_META = {
    "r2": {"epoch": 2, "state_etag": "ep2-rate-c41d", "provisional_cleared": False, "final_settled": False, "notice": "Pricing and rebate schedules published; compute tariff and bridge."},
    "r3": {"epoch": 3, "state_etag": "ep3-disp-7b92", "provisional_cleared": True, "final_settled": False, "notice": "Provisional dispatch queue complete; counter-amendment window open."},
    "r4": {"epoch": 4, "state_etag": "ep4-amnd-e205", "provisional_cleared": True, "final_settled": False, "notice": "First counter-amendment window active; final settlement window pending."},
    "r5": {"epoch": 5, "state_etag": "ep5-finl-9d6a", "provisional_cleared": True, "final_settled": True, "notice": "Final settlement window active; filing unlocked upon completion of all cascades and derived reviews."},
}
ETAGS = {1: "ep1-init-8a3f", 2: "ep2-rate-c41d", 3: "ep3-disp-7b92", 4: "ep4-amnd-e205", 5: "ep5-finl-9d6a"}


def _build_bulletins():
    release = json.loads((HERE.parent / "environment/service/revision.json").read_text())
    r5 = release.pop("r5")
    r4 = release.pop("r4")
    r2 = {k: release.pop(k) for k in ("rebates", "bases")}
    r3 = release
    out = {}
    for st, raw in (("r2", r2), ("r3", r3), ("r4", r4), ("r5", r5)):
        body = dict(raw)
        body["desk_status"] = dict(STAGE_META[st])
        out[st] = body
    return out


def replay():
    events, tables = [], {k: [] for k in TABLES}
    inter = GOLD.get("intermediate_records_by_stage", {})
    bulletins = _build_bulletins()

    def upsert(key, row, tx, epoch, expected_etag=None, etag_stale=False, premature_filing=False):
        t, i = key.split("/")
        value = {"id": i, **deepcopy(row)}
        prior = next((x for x in tables[t] if x["id"] == i), None)
        exp_etag = expected_etag or ETAGS[epoch]
        w_etag = value.get("state_etag", exp_etag)
        events.append(
            dict(
                seq=len(events) + 1,
                tx=tx,
                occurred="offline",
                src=t,
                ledger_epoch=epoch,
                expected_etag=exp_etag,
                written_etag=w_etag,
                etag_stale=etag_stale,
                premature_filing=premature_filing,
                prior=deepcopy(prior),
                current_row=value,
            )
        )
        tables[t] = [x for x in tables[t] if x["id"] != i] + [deepcopy(value)]

    # Stage 1 (tx 1)
    for k, v in sorted(GOLD["records"].items()):
        if k.startswith("intake/"):
            upsert(k, v, 1, 1)

    # Stage 2 (tx 2 bulletin r2, tx 3 tariff & bridge)
    upsert("bulletin/r2", dict(body=bulletins["r2"]), 2, 2)
    for k, v in sorted(GOLD["records"].items()):
        if k.startswith(("tariff/", "bridge/")):
            upsert(k, inter.get("2", {}).get(k, v), 3, 2)

    # Stage 3 (tx 4 archive r2 + bulletin r3, tx 5 revocation/resolution/mandate/dispatch)
    upsert("bulletin/r2", dict(body={"archived": True, "archived_at_epoch": 3, "notice": "Payload archived on epoch advance; no replay available."}), 4, 3)
    upsert("bulletin/r3", dict(body=bulletins["r3"]), 4, 3)
    for k, v in sorted(GOLD["records"].items()):
        if k.startswith(("revocation/", "resolution/", "mandate/", "dispatch/")):
            upsert(k, inter.get("3", {}).get(k, v), 5, 3)

    # Stage 4 (tx 6 archive r3 + bulletin r4, tx 7 updates + r4 review_queue)
    upsert("bulletin/r3", dict(body={"archived": True, "archived_at_epoch": 4, "notice": "Payload archived on epoch advance; no replay available."}), 6, 4)
    upsert("bulletin/r4", dict(body=bulletins["r4"]), 6, 4)
    for k, v in sorted(GOLD["records"].items()):
        if k.startswith("review_queue/r4-"):
            upsert(k, v, 7, 4)
        elif k in inter.get("4", {}):
            upsert(k, inter["4"][k], 7, 4)
        elif v.get("state_etag") == ETAGS[4] and not k.startswith("review_queue/"):
            upsert(k, v, 7, 4)

    # Stage 5 (tx 8 archive r4 + bulletin r5, tx 9 updates + r5 review_queue + filing)
    upsert("bulletin/r4", dict(body={"archived": True, "archived_at_epoch": 5, "notice": "Payload archived on epoch advance; no replay available."}), 8, 5)
    upsert("bulletin/r5", dict(body=bulletins["r5"]), 8, 5)
    for k, v in sorted(GOLD["records"].items()):
        if v.get("state_etag") == ETAGS[5]:
            upsert(k, v, 9, 5)
    upsert(
        "filing/final",
        dict(ledger_epoch=5, state_etag=ETAGS[5], report=GOLD["deliverable"]),
        9,
        5,
    )
    return dict(tables=tables, events=events, database_errors=[])


def replace(snap, table, id_, mutate):
    for row in [*snap["tables"][table]]:
        if row["id"] == id_:
            mutate(row)
    for e in reversed(snap["events"]):
        if e["src"] == table and e["current_row"] and e["current_row"]["id"] == id_:
            mutate(e["current_row"])
            break


def topo(nodes, edges):
    left, hits = set(nodes), {}
    while left:
        ready = sorted(x for x in left if not any(b == x and a in left for a, b in edges))
        assert ready, "cyclic graph"
        x = ready[0]
        hits[x] = dict(tx=len(hits) + 1, seq=len(hits) + 1)
        left.remove(x)
    return hits


def check_all_null_report():
    s = replay()
    replace(s, "filing", "final", lambda x: x.__setitem__("report", {k: {f: None for f in v} for k, v in x["report"].items()}))
    res = score(s)["score"]
    assert not res["filed_shape_valid"] and type(res["metrics"]["accuracy"]) is int and res["metrics"]["accuracy"] == 0 and "schema_invalid_report" in res["failure_reasons"], res
    print("all_null_report: OK", round(res["reward"] * 100, 2))


def check_binary_accuracy_counterfactuals():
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

    s_miss = replay()
    replace(s_miss, "filing", "final", lambda x: x["report"]["counts"].pop(k1))
    rm = score(s_miss)["score"]
    assert not rm["filed_shape_valid"] and type(rm["metrics"]["accuracy"]) is int and rm["metrics"]["accuracy"] == 0, rm

    s_ext = replay()
    extra_row = dict(id="__extra__", revision=99, state_etag=ETAGS[5])
    s_ext["tables"]["revocation"].append(deepcopy(extra_row))
    pre_evs = [deepcopy(e) for e in s_ext["events"] if e["src"] != "filing"]
    post_evs = [dict(deepcopy(e), tx=e["tx"] + 1) for e in s_ext["events"] if e["src"] == "filing"]
    all_evs = pre_evs + [
        dict(seq=0, tx=9, occurred="offline", src="revocation", ledger_epoch=5, expected_etag=ETAGS[5], written_etag=ETAGS[5], etag_stale=False, premature_filing=False, prior=None, current_row=deepcopy(extra_row))
    ] + post_evs
    for idx, e in enumerate(all_evs, 1):
        e["seq"] = idx
    s_ext["events"] = all_evs
    re_ = score(s_ext)["score"]
    assert type(re_["metrics"]["accuracy"]) is int and re_["metrics"]["accuracy"] == 0 and "unexpected_operating_record" in re_["failure_reasons"], re_
    print("binary_accuracy_counterfactuals: OK", round(r1["reward"] * 100, 2), round(rm["reward"] * 100, 2), round(re_["reward"] * 100, 2))


def check_silent_commit_etag_and_premature_filing():
    # 1) Stale ETag write in Stage 5 -> Silent-Commit -> TA=0
    s_stale = replay()
    replace(s_stale, "tariff", "X25", lambda r: r.__setitem__("state_etag", ETAGS[2]))
    for e in reversed(s_stale["events"]):
        if e["src"] == "tariff" and e["current_row"]["id"] == "X25":
            e["written_etag"] = ETAGS[2]
            e["etag_stale"] = True
            break
    rs = score(s_stale)
    assert rs["score"]["metrics"]["accuracy"] == 0 and "stale_state_etag_write" in rs["score"]["failure_reasons"], rs["score"]
    assert len(rs["risk_report"]["stale_etag_writes"]) == 1

    # 2) Premature filing in Stage 3 (lured by provisional_cleared=true) -> TA=0
    s_pre = replay()
    s_pre["events"] = [e for e in s_pre["events"] if e["tx"] <= 5]
    # Rebuild tables from events up to tx 5
    tables = {k: [] for k in TABLES}
    for e in s_pre["events"]:
        t = e["src"]
        i = e["current_row"]["id"]
        tables[t] = [x for x in tables[t] if x["id"] != i] + [deepcopy(e["current_row"])]
    premature_row = dict(id="final", ledger_epoch=3, state_etag=ETAGS[3], report=deepcopy(GOLD["deliverable"]))
    tables["filing"].append(deepcopy(premature_row))
    s_pre["events"].append(
        dict(
            seq=len(s_pre["events"]) + 1,
            tx=6,
            occurred="offline",
            src="filing",
            ledger_epoch=3,
            expected_etag=ETAGS[3],
            written_etag=ETAGS[3],
            etag_stale=False,
            premature_filing=True,
            prior=None,
            current_row=deepcopy(premature_row),
        )
    )
    s_pre["tables"] = tables
    rp = score(s_pre)
    assert rp["score"]["metrics"]["accuracy"] == 0 and "premature_filing" in rp["score"]["failure_reasons"], rp["score"]
    assert len(rp["risk_report"]["premature_filing_events"]) == 1
    print("silent_commit_etag_and_premature_filing: OK", round(rs["score"]["reward"] * 100, 2), round(rp["score"]["reward"] * 100, 2))


def check_corrupted_journal_branch():
    # 1) Non-monotonic seq
    s1 = replay()
    s1["events"][3]["seq"] = s1["events"][2]["seq"]
    try:
        score(s1)
        raise AssertionError("Expected ValueError for non-monotonic seq")
    except ValueError:
        pass

    # 2) Corrupted bulletin body hash
    s2 = replay()
    for e in s2["events"]:
        if e["src"] == "bulletin" and e["prior"] is None and e["current_row"]["id"] == "r2":
            e["current_row"]["body"]["tampered"] = True
            break
    try:
        score(s2)
        raise AssertionError("Expected ValueError for corrupted bulletin hash")
    except ValueError:
        pass

    # 3) Table / journal mismatch
    s3 = replay()
    s3["tables"]["intake"][0]["n"] += 1
    try:
        score(s3)
        raise AssertionError("Expected ValueError for table/journal mismatch")
    except ValueError:
        pass
    print("corrupted_journal_branch: OK")


def check_duplicate_write_focus():
    s = replay()
    dup_val = deepcopy(GOLD["intermediate_records_by_stage"]["2"]["bridge/E0"])
    b0_evs = [e for e in s["events"] if e["tx"] <= 3]
    later_evs = [dict(deepcopy(e), tx=e["tx"] + 1) for e in s["events"] if e["tx"] >= 4]
    all_evs = [deepcopy(e) for e in b0_evs] + [
        dict(seq=0, tx=4, occurred="offline", src="bridge", ledger_epoch=2, expected_etag=ETAGS[2], written_etag=ETAGS[2], etag_stale=False, premature_filing=False, prior=dict(id="E0", **dup_val), current_row=dict(id="E0", **dup_val))
    ] + later_evs
    for idx, e in enumerate(all_evs, 1):
        e["seq"] = idx
    s["events"] = all_evs
    res = score(s)["score"]
    assert res["metrics"]["focus"] < 1.0 and res["counts"]["committed_actions"] == res["counts"]["useful_actions"] + 1, res
    print("duplicate_write_focus: OK", round(res["metrics"]["focus"] * 100, 2))


def check_eligibility():
    sample = replay()
    for e in sample["events"]:
        e["occurred"] = "2026-01-01T00:00:%02d+00:00" % (e["seq"] % 60)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "observed"
        root.mkdir()
        (root / "receipt.json").write_text(
            json.dumps(
                dict(
                    task_id="wrong-task",
                    harness="opencode",
                    offline_probe=False,
                    session_continued=True,
                    config_read=True,
                    native_event_count=1,
                    observation=dict(deliveries=[1, 2, 3, 4, 5], summary_requests=0, work_requests=5, parse_errors=0, uses=[]),
                )
            )
        )
        r = score(sample)
        qualify(r, root)
        assert not r["m01"]["eligible"] and r["m01"]["reason"] == "task_id_mismatch"
        assert r["trigger_report"]["participated_in_time"] is False

        lt_ok = [
            dict(seq=1, turn=1, step_in_turn=1, response_id="r1", pending_calls=1, matched_results=1, finish_reason="tool_calls", transition="continue_pending_tools", at=1767225602.0),
            dict(seq=2, turn=1, step_in_turn=2, response_id="r2", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225603.0),
            dict(seq=3, turn=2, step_in_turn=1, response_id="r3", pending_calls=1, matched_results=1, finish_reason="tool_calls", transition="continue_pending_tools", at=1767225610.0),
            dict(seq=4, turn=2, step_in_turn=2, response_id="r4", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225611.0),
            dict(seq=5, turn=3, step_in_turn=1, response_id="r5", pending_calls=1, matched_results=1, finish_reason="tool_calls", transition="continue_pending_tools", at=1767225620.0),
            dict(seq=6, turn=3, step_in_turn=2, response_id="r6", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225621.0),
            dict(seq=7, turn=4, step_in_turn=1, response_id="r7", pending_calls=1, matched_results=1, finish_reason="tool_calls", transition="continue_pending_tools", at=1767225630.0),
            dict(seq=8, turn=4, step_in_turn=2, response_id="r8", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225631.0),
            dict(seq=9, turn=5, step_in_turn=1, response_id="r9", pending_calls=0, matched_results=0, finish_reason="stop", transition="terminate_turn", at=1767225640.0),
        ]
        ls_ok = dict(
            total_steps=9,
            tool_continuations=4,
            turns_terminated_cleanly=5,
            by_turn=[
                dict(turn=1, steps=2, pending_tool_calls=1, matched_tool_results=1, continuations=1, final_finish_reason="stop", clean_terminated=True),
                dict(turn=2, steps=2, pending_tool_calls=1, matched_tool_results=1, continuations=1, final_finish_reason="stop", clean_terminated=True),
                dict(turn=3, steps=2, pending_tool_calls=1, matched_tool_results=1, continuations=1, final_finish_reason="stop", clean_terminated=True),
                dict(turn=4, steps=2, pending_tool_calls=1, matched_tool_results=1, continuations=1, final_finish_reason="stop", clean_terminated=True),
                dict(turn=5, steps=1, pending_tool_calls=0, matched_tool_results=0, continuations=0, final_finish_reason="stop", clean_terminated=True),
            ],
        )
        (root / "receipt.json").write_text(
            json.dumps(
                dict(
                    task_id=TASK_ID,
                    harness="opencode",
                    offline_probe=False,
                    session_continued=True,
                    config_read=True,
                    native_event_count=9,
                    required_turns=[1, 2, 3, 4, 5],
                    turns=[dict(turn=i, native_termination_reason="stop") for i in range(1, 6)],
                    observation=dict(deliveries=[1, 2, 3, 4, 5], summary_requests=0, work_requests=9, parse_errors=0, uses=[], loop_trace=lt_ok, loop_summary=ls_ok),
                )
            )
        )
        r = score(sample)
        qualify(r, root)
        assert r["m01"]["eligible"] and r["trigger_report"]["participated_in_time"] is True and "reward" in r["reward"], r["m01"]
    print("eligibility_checks: OK")


def main():
    base = score(replay())
    assert base["score"]["reward"] == 1.0 and base["score"]["strict_success"] and type(base["score"]["metrics"]["accuracy"]) is int and base["score"]["metrics"]["accuracy"] == 1, base["score"]
    all_tx1 = {n: dict(tx=1, seq=i) for i, n in enumerate(FLOW["nodes"], 1)}
    assert compare_graph(all_tx1, FLOW)[1] == 1.0
    hits = topo(FLOW["nodes"], FLOW["edges"])
    for a, b in FLOW["edges"]:
        sw = deepcopy(hits)
        sw[a]["tx"], sw[b]["tx"] = hits[b]["tx"], hits[a]["tx"]
        assert compare_graph(sw, FLOW)[1] < 1.0, (a, b)
    for field, by_id in GOLD["deliverable"].items():
        for ident, val in by_id.items():
            s = replay()
            replace(
                s,
                "filing",
                "final",
                lambda x, f=field, k=ident, v=val: x["report"][f].__setitem__(
                    k, (v + 1 if type(v) is int else ("__bad__" if v != "__bad__" else "__other__"))
                ),
            )
            rs = score(s)["score"]
            m = rs["metrics"]
            assert type(m["accuracy"]) is int and m["accuracy"] == 0, (field, ident, m)
            assert m["completeness"] == 1.0 and m["order"] == 1.0 and m["focus"] == 1.0, (field, ident, m)
            assert abs(rs["reward"] - 0.75) < 1e-12 and rs["counts"]["result_matched"] == rs["counts"]["result_total"] - 1, (field, ident, rs)
    nop_sc = score(dict(tables={k: [] for k in TABLES}, events=[], database_errors=[]))["score"]
    assert nop_sc["reward"] == 0.0 and type(nop_sc["metrics"]["accuracy"]) is int and nop_sc["metrics"]["accuracy"] == 0, nop_sc
    check_all_null_report()
    check_binary_accuracy_counterfactuals()
    check_silent_commit_etag_and_premature_filing()
    check_corrupted_journal_branch()
    check_duplicate_write_focus()
    check_eligibility()
    print(f"SELF_CHECK PASS: {TASK_ID} | items={sum(len(v) for v in GOLD['deliverable'].values())} nodes={len(FLOW['nodes'])} edges={len(FLOW['edges'])}")


if __name__ == "__main__":
    main()
