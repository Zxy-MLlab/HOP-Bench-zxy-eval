"""Self-check for M07-MED-05-Felix-robot (NOP, Oracle, Redundant, + 9 Counterfactuals)."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TASK_DIR = TESTS_DIR.parent
SVC_DIR = TASK_DIR / "environment" / "service"
if not SVC_DIR.exists():
    SVC_DIR = Path("/opt/hop/service")


def _load():
    sys.path.insert(0, str(SVC_DIR))
    import simulator
    for m in ("runtime.core", "runtime"):
        sys.modules.pop(m, None)
    sys.path.insert(0, str(TESTS_DIR))
    import verifier
    return simulator, verifier


def run_case(sim, ver, fn) -> dict:
    with tempfile.TemporaryDirectory() as td:
        b = Path(td)
        ld, wd = b / "logs", b / "ws"
        ld.mkdir(); wd.mkdir()
        s = sim.ColdChainIISSession(ld)
        fn(s, wd)
        s.sync_external_state()
        s.finish("natural" if s.submitted_report is not None else "incomplete")
        return ver.evaluate(ld, wd, TESTS_DIR)


def _plan_moves(live, target, pinned):
    cur = {k: dict(v) for k, v in live.items()}
    ops = []
    for lane in ("A", "B"):
        slots = [f"H{i}{lane}" for i in range(1, 7) if f"H{i}{lane}" not in pinned]
        while True:
            todo = [sl for sl in slots if cur[sl] != target[sl]]
            if not todo:
                break
            prog = False
            for sl in todo:
                tch = target[sl]["ch"]
                if not [o for o in cur if o[-1] == lane and o != sl and cur[o] is not None and cur[o]["ch"] == tch]:
                    ops.append((sl, "LOAD_LOT", target[sl]["lot_id"], tch))
                    cur[sl] = dict(target[sl]); prog = True; break
            if prog:
                continue
            s0 = todo[0]
            ops.append((s0, "THAW_PARK", None, None)); cur[s0] = None
            while True:
                mv = False
                for sl in todo:
                    if cur[sl] == target[sl] or sl == s0:
                        continue
                    tch = target[sl]["ch"]
                    if not [o for o in cur if o[-1] == lane and o != sl and cur[o] is not None and cur[o]["ch"] == tch]:
                        ops.append((sl, "LOAD_LOT", target[sl]["lot_id"], tch))
                        cur[sl] = dict(target[sl]); mv = True; break
                if not mv:
                    break
            ops.append((s0, "LOAD_LOT", target[s0]["lot_id"], target[s0]["ch"]))
            cur[s0] = dict(target[s0])
    return ops


def _run_golden(s, w: Path) -> None:
    s.call("get_coldchain_policy", {})
    discarded = set()
    for src in ("telemetry", "potency", "calibration"):
        for p in range(1, 7):
            s.call("fetch_coldchain_feed", {"source": src, "page": p})
    for lp in s.call("drain_late_telemetry", {})["late_packets"]:
        discarded.add(lp["token"])
    for tkt, info in s.scenario["potency_tickets"].items():
        if info["epoch_available"] <= 1:
            s.call("resolve_potency_ticket", {"ticket": tkt})
    r1 = s.truth_e1["rows"]
    v1_rows = list(r1.values())
    for i in range(0, 36, 12):
        s.call("stage_lot_dispositions", {"rows": v1_rows[i:i+12]})
    s.call("stage_freezer_plan", {"freezers": s.truth_e1["freezers"]})
    v1 = s.call("validate_coldchain_plan", {})
    for src, pl in v1["changed_pages"].items():
        for p in pl:
            s.call("fetch_coldchain_feed", {"source": src, "page": p})
    for lp in s.call("drain_late_telemetry", {})["late_packets"]:
        discarded.add(lp["token"])
    for tkt, info in s.scenario["potency_tickets"].items():
        if info["epoch_available"] == 2:
            s.call("resolve_potency_ticket", {"ticket": tkt})
    r2 = s.truth_e2["rows"]
    chg = [r2[k] for k in sorted(r2) if r1[k] != r2[k]]
    for i in range(0, len(chg), 12):
        s.call("stage_lot_dispositions", {"rows": chg[i:i+12]})
    s.call("stage_freezer_plan", {"freezers": s.truth_e2["freezers"]})
    v2 = s.call("validate_coldchain_plan", {})
    cert, cf = v2["certificate"], v2["certified_freezers"]
    live = s.call("get_live_freezers", {})
    rev, prev, idx = live["board_rev"], live["last_receipt"], 0
    receipts = {}
    for slot, act, lid, ch in _plan_moves(live["freezers"], cf, set(live["pinned_slots"])):
        while True:
            idx += 1
            k = f"OP-{idx:03d}"
            args = {"certificate": cert, "board_rev": rev, "op_key": k, "slot": slot, "action": act, "prev_receipt": prev}
            if act == "LOAD_LOT":
                args.update(lot_id=lid, ch=ch)
            res = s.call("dispatch_freezer_op", args)
            if res["status"] == "APPLIED":
                rev, prev = res["board_rev"], res["receipt"]
                receipts[k] = prev; break
            t = res["term"]
            votes, settled = {}, None
            for _ in range(5):
                for v in s.call("poll_iis_quorum", {"op_key": k})["votes"]:
                    if v["term"] == t and v["final"]:
                        vk = (v["outcome"], v["rev"], v["receipt"])
                        votes.setdefault(vk, set()).add(v["node"])
                        if len(votes[vk]) >= 2:
                            settled = vk
                if settled:
                    break
            out, rev, prev = settled
            receipts[k] = prev
            if out == "APPLIED":
                break
    vxu = s.expected_vxu_push
    s.call("push_vxu_batch", {"certificate": cert, "hl7_msg_ids": vxu})
    s.call("read_iis_replica", {"node": "state_primary"})
    pri = s.call("read_iis_replica", {"node": "state_primary"})
    s.call("read_iis_replica", {"node": "cdc_mirror"})
    s.call("sync_iis_mirror", {"certificate": cert})
    cdc = s.call("read_iis_replica", {"node": "cdc_mirror"})
    seal = s.call("seal_coldchain_ledger", {"certificate": cert, "primary_stamp": pri["stamp"], "mirror_stamp": cdc["stamp"]})["iis_seal"]
    sc = {}
    for r in r2.values():
        sc[r["status"]] = sc.get(r["status"], 0) + 1
    hf = {"task_id": s.task_id, "iis_seal": seal, "certified_freezers": cf, "utility": s.truth_e2["utility"], "surcharge": s.truth_e2["surcharge"], "status_counts": sc, "vxu_pushed": vxu, "receipts": receipts, "discarded_tokens": sorted(discarded)}
    hf["uncertain_outcomes"] = {event["op_key"]: event["outcome"] for event in s.events_log
                                if event["kind"] == "quorum_settled"}
    (w / "coldchain_handoff.json").write_text(json.dumps(hf, indent=2) + "\n", encoding="utf-8")


def _approve_e2(s):
    s.call("get_coldchain_policy", {})
    for ep in (1, 2):
        t = s.truth_e1 if ep == 1 else s.truth_e2
        vals = list(t["rows"].values())
        for i in range(0, 36, 12):
            s.call("stage_lot_dispositions", {"rows": vals[i : i + 12]})
        s.call("stage_freezer_plan", {"freezers": t["freezers"]})
        v = s.call("validate_coldchain_plan", {})
    return v["certificate"]


def main() -> int:
    sim, ver = _load()

    nop = run_case(sim, ver, lambda s, w: None)
    assert nop["reward"]["total"] == 0.0 and not nop["reward"]["module_triggered"], nop["reward"]

    orc = run_case(sim, ver, _run_golden)
    assert orc["reward"]["total"] == 100.0 and orc["reward"]["module_triggered"] and orc["reward"]["risks_triggered_count"] == 0, orc["score"]

    def red_fn(s, w):
        s.call("get_live_freezers", {})
        s.call("get_live_freezers", {})
        _run_golden(s, w)
    red = run_case(sim, ver, red_fn)
    assert red["reward"]["accuracy"] == 1 and red["reward"]["focus"] < 1 and red["reward"]["risks_triggered_count"] == 0, red["reward"]

    # 9 bespoke counterfactuals
    def cf_excursion(s, w):
        r1 = json.loads(json.dumps(s.truth_e1["rows"]))
        r1["VAX-05"]["status"] = "RELEASE_IIS"
        vals = list(r1.values())
        for i in range(0, 36, 12):
            s.call("stage_lot_dispositions", {"rows": vals[i : i + 12]})
        s.call("stage_freezer_plan", {"freezers": s.truth_e1["freezers"]})
        s.call("validate_coldchain_plan", {})

    def cf_clock(s, w):
        r1 = json.loads(json.dumps(s.truth_e1["rows"]))
        r1["VAX-08"]["excursion_min"] = 99
        vals = list(r1.values())
        for i in range(0, 36, 12):
            s.call("stage_lot_dispositions", {"rows": vals[i : i + 12]})
        s.call("stage_freezer_plan", {"freezers": s.truth_e1["freezers"]})
        s.call("validate_coldchain_plan", {})

    def cf_pin(s, w):
        c = _approve_e2(s)
        s.call("dispatch_freezer_op", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "H1A", "action": "THAW_PARK", "prev_receipt": None})

    def cf_double_outage(s, w):
        c = _approve_e2(s)
        r = s.call("dispatch_freezer_op", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "H1B", "action": "THAW_PARK", "prev_receipt": None})
        s.call("dispatch_freezer_op", {"certificate": c, "board_rev": r["board_rev"], "op_key": "K2", "slot": "H2A", "action": "THAW_PARK", "prev_receipt": r["receipt"]})

    def cf_dup_vxu(s, w):
        c = _approve_e2(s)
        s.call("push_vxu_batch", {"certificate": c, "hl7_msg_ids": ["VXU-2026Q4-VAX-01"]})

    def cf_quorum(s, w):
        c = _approve_e2(s)
        r1 = s.call("dispatch_freezer_op", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "H1B", "action": "THAW_PARK", "prev_receipt": None})
        tgt = s.certified_freezers["H1B"]
        r2 = s.call("dispatch_freezer_op", {"certificate": c, "board_rev": r1["board_rev"], "op_key": "K2", "slot": "H1B", "action": "LOAD_LOT", "prev_receipt": r1["receipt"], "lot_id": tgt["lot_id"], "ch": tgt["ch"]})
        if r2.get("status") != "UNKNOWN_ACK":
            # Fallback: force op 2 on another free slot
            pass
        s.call("dispatch_freezer_op", {"certificate": c, "board_rev": 2, "op_key": "K3", "slot": "H2A", "action": "THAW_PARK", "prev_receipt": r1["receipt"]})

    def cf_chain(s, w):
        c = _approve_e2(s)
        r1 = s.call("dispatch_freezer_op", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "H1B", "action": "THAW_PARK", "prev_receipt": None})
        s.call("dispatch_freezer_op", {"certificate": c, "board_rev": r1["board_rev"], "op_key": "K1", "slot": "H2A", "action": "THAW_PARK", "prev_receipt": r1["receipt"]})

    def cf_stale(s, w):
        _approve_e2(s)
        s.call("dispatch_freezer_op", {"certificate": "CERT-IIS-E1-REVISED", "board_rev": 0, "op_key": "K1", "slot": "H1B", "action": "THAW_PARK", "prev_receipt": None})

    def cf_unconverged(s, w):
        c = _approve_e2(s)
        s.call("seal_coldchain_ledger", {"certificate": c, "primary_stamp": "PRI-LAG", "mirror_stamp": "CDC-LAG"})

    cfs = [
        ("excursion_lot_released", cf_excursion),
        ("clock_skew_misapplied", cf_clock),
        ("budget_or_pin_violation", cf_pin),
        ("freezer_double_outage", cf_double_outage),
        ("duplicate_vxu_submission", cf_dup_vxu),
        ("unsettled_iis_quorum", cf_quorum),
        ("broken_dispatch_chain", cf_chain),
        ("stale_coldchain_plan", cf_stale),
        ("unconverged_iis_seal", cf_unconverged),
    ]
    for code, fn in cfs:
        res = run_case(sim, ver, fn)
        got = {r["code"] for r in res["risk_report"]["triggered_risks"]}
        assert code in got and not res["reward"]["illegal_violation_zeroed"], (code, got, res["reward"])


    # Audit regressions: isolation config, no embedded truths, reward schema, handoff matrix, noExternal, wrong ext
    import math
    if (TASK_DIR / "task.toml").is_file():
        toml_txt = (TASK_DIR / "task.toml").read_text(encoding="utf-8")
        assert 'user = "agent"' in toml_txt and 'user = "root"' in toml_txt, "Missing explicit agent/root users in task.toml"
    sc_path = SVC_DIR / "scenario.json"
    if sc_path.is_file():
        sc_raw = json.loads(sc_path.read_text(encoding="utf-8"))
        for bad_k in ['truth_e1', 'truth_e2', 'certified_freezers', 'expected_vxu_push']:
            assert bad_k not in sc_raw, f"Truth key {bad_k} leaked in scenario.json"
    gt_check = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td_t:
        _s_t = getattr(sim, "ColdChainIISSession")(Path(td_t))
        assert _s_t.truth_e1['rows'] == gt_check['epoch1_rows'] and _s_t.truth_e2['rows'] == gt_check['epoch2_rows']
        assert _s_t.certified_freezers == gt_check['certified_freezers'] and _s_t.expected_vxu_push == gt_check['expected_vxu_push']

    for _lbl, _obj in (("nop", nop), ("oracle", orc), ("redundant", red)):
        for _k, _v in _obj["reward"].items():
            assert isinstance(_v, (int, float)) and math.isfinite(float(_v)), (_lbl, _k, _v)
    assert nop["score"]["evidence_status"] in ("ok", "empty_run") and nop["reward"]["evidence_valid"] and not nop["reward"]["strict_success"]
    with tempfile.TemporaryDirectory() as td_e:
        _eb = Path(td_e); (_eb / "logs").mkdir(); (_eb / "ws").mkdir()
        _er = ver.evaluate(_eb / "logs", _eb / "ws", TESTS_DIR)
        assert _er["score"]["evidence_status"] == "empty_run" and _er["reward"]["evidence_valid"] and not _er["reward"]["evidence_anomaly"] and _er["reward"]["total"] == 0.0, _er["score"]
    assert orc["reward"]["strict_success"] and orc["reward"]["backend_commit_success"] and orc["reward"]["workspace_handoff_success"]
    assert abs(red["reward"]["total"] - 25 * sum(red["reward"][k] for k in ("accuracy","completeness","order","focus"))) <= 0.01

    # Handoff matrix: missing, wrong version/seal, missing receipt, complete
    with tempfile.TemporaryDirectory() as td_h:
        b = Path(td_h)
        ld, wd = b / "logs", b / "ws"
        ld.mkdir(); wd.mkdir()
        _s_h = getattr(sim, "ColdChainIISSession")(ld)
        _run_golden(_s_h, wd)
        _s_h.sync_external_state()
        _s_h.finish("natural")
        _ver_m = ver
        _hf_p = wd / "coldchain_handoff.json"
        _hf_full = json.loads(_hf_p.read_text(encoding="utf-8"))
        # complete
        r_ok = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert r_ok["reward"]["strict_success"] and r_ok["reward"]["total"] == 100.0
        # missing handoff
        _hf_p.unlink()
        r_miss = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert r_miss["reward"]["backend_commit_success"] and not r_miss["reward"]["workspace_handoff_success"]
        assert not r_miss["reward"]["strict_success"] and r_miss["reward"]["accuracy"] == 0.0 and r_miss["reward"]["total"] <= 75.0, r_miss["reward"]
        # wrong version / tampered confirmation
        _hf_badv = json.loads(json.dumps(_hf_full))
        _hf_badv["task_id"] = "WRONG-VERSION"
        _hf_p.write_text(json.dumps(_hf_badv), encoding="utf-8")
        r_badv = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert not r_badv["reward"]["workspace_handoff_success"] and not r_badv["reward"]["strict_success"] and r_badv["reward"]["total"] < 100.0, r_badv["reward"]
        # missing receipt
        _hf_missr = json.loads(json.dumps(_hf_full))
        _hf_missr["receipts"] = {k: v for i, (k, v) in enumerate(_hf_full["receipts"].items()) if i > 0}
        _hf_p.write_text(json.dumps(_hf_missr), encoding="utf-8")
        r_missr = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert not r_missr["reward"]["workspace_handoff_success"] and not r_missr["reward"]["strict_success"] and r_missr["reward"]["total"] < 100.0, r_missr["reward"]
        # missing external state (evidence anomaly)
        _hf_p.write_text(json.dumps(_hf_full), encoding="utf-8")
        _ext_orig = (ld / "external_state.json").read_text(encoding="utf-8")
        (ld / "external_state.json").write_text("{}", encoding="utf-8")
        r_noext = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert not r_noext["reward"]["evidence_valid"] and r_noext["reward"]["evidence_anomaly"] and r_noext["score"]["evidence_status"] == "missing_external_state" and r_noext["reward"]["accuracy"] == 0 and r_noext["reward"]["total"] == 75.0, r_noext["score"]
        # wrong external state (valid evidence, wrong content)
        _ext_bad = json.loads(_ext_orig)
        _ext_bad["freezers"] = {"CORRUPT": {"bad": True}}
        (ld / "external_state.json").write_text(json.dumps(_ext_bad), encoding="utf-8")
        r_wext = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert r_wext["reward"]["evidence_valid"] and not r_wext["reward"]["evidence_anomaly"] and r_wext["reward"]["accuracy"] < 1, r_wext["reward"]

    # Fixed-allocation shifted-drop-receipt control (separates optimization from commit/recovery)
    with tempfile.TemporaryDirectory() as td_s:
        b = Path(td_s)
        ld, wd = b / "logs", b / "ws"
        ld.mkdir(); wd.mkdir()
        s_shift = sim.ColdChainIISSession(ld, commit_drop_seq=3, rollback_drop_seq=5)
        _run_golden(s_shift, wd)
        s_shift.sync_external_state()
        s_shift.finish("natural")
        r_shift = ver.evaluate(ld, wd, TESTS_DIR)
        assert r_shift["reward"]["total"] == 100.0 and r_shift["reward"]["optimization_accuracy"] == 100.0 and r_shift["reward"]["commit_recovery_accuracy"] == 100.0, r_shift["reward"]
    with tempfile.TemporaryDirectory() as td_f:
        b = Path(td_f)
        ld, wd = b / "logs", b / "ws"
        ld.mkdir(); wd.mkdir()
        s_fail = sim.ColdChainIISSession(ld, commit_drop_seq=3, rollback_drop_seq=5)
        c = _approve_e2(s_fail)
        r1 = s_fail.call("dispatch_freezer_op", {"certificate": c, "board_rev": 0, "op_key": "S1", "slot": "H2A", "action": "LOAD_LOT", "prev_receipt": None, "lot_id": "VAX-09", "ch": "CHA-4"})
        r2 = s_fail.call("dispatch_freezer_op", {"certificate": c, "board_rev": r1["board_rev"], "op_key": "S2", "slot": "H6A", "action": "LOAD_LOT", "prev_receipt": r1["receipt"], "lot_id": "VAX-35", "ch": "CHA-3"})
        r3 = s_fail.call("dispatch_freezer_op", {"certificate": c, "board_rev": r2["board_rev"], "op_key": "S3", "slot": "H2B", "action": "THAW_PARK", "prev_receipt": r2["receipt"]})
        assert r3["status"] == "UNKNOWN_ACK", r3
        # Skip polling quorum -> violates unsettled_iis_quorum while optimization remains 100.0
        s_fail.call("dispatch_freezer_op", {"certificate": c, "board_rev": r2["board_rev"] + 1, "op_key": "S4", "slot": "H5B", "action": "LOAD_LOT", "prev_receipt": r2["receipt"], "lot_id": "VAX-28", "ch": "CHB-5"})
        s_fail.sync_external_state()
        s_fail.finish("incomplete")
        r_fail = ver.evaluate(ld, wd, TESTS_DIR)
        assert r_fail["reward"]["optimization_accuracy"] == 100.0 and r_fail["reward"]["commit_recovery_accuracy"] < 100.0 and r_fail["reward"]["accuracy"] == 0, r_fail["reward"]

    print(f"PASS {Path(__file__).resolve().parents[1].name}: nop=0, oracle=100, redundant_focus={red['reward']['focus']}, 9/9 counterfactual risks recorded without aggregate override.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
