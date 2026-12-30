"""Self-check for M07-MED-04-Felix-robot (NOP, Oracle, Redundant, + 9 Counterfactuals)."""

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


def _load_modules():
    sys.path.insert(0, str(SVC_DIR))
    import simulator  # noqa: E402
    for m in ("runtime.core", "runtime"):
        sys.modules.pop(m, None)
    sys.path.insert(0, str(TESTS_DIR))
    import verifier  # noqa: E402
    return simulator, verifier


def run_case(sim_mod, ver_mod, fn) -> dict:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        log_dir = base / "logs"
        ws_dir = base / "ws"
        log_dir.mkdir()
        ws_dir.mkdir()
        sess = sim_mod.PathologyCutoverSession(log_dir)
        fn(sess, ws_dir)
        sess.sync_external_state()
        sess.finish("natural" if sess.submitted_report is not None else "incomplete")
        return ver_mod.evaluate(log_dir, ws_dir, TESTS_DIR)


def _prep_certified(sess):
    """Bring session cleanly to Epoch 2 CERTIFIED state and return (val2, discarded_tokens)."""
    discarded = set()
    res_ihc = set()
    for src in ("grossing", "synoptic", "cosign"):
        for p in range(1, 7):
            sess.call("pull_lis_feed", {"source": src, "page": p})
    for lp in sess.call("drain_late_amendments", {})["late_packets"]:
        discarded.add(lp["token"])
    for tkt, info in sess.scenario["ihc_tickets"].items():
        if info["epoch_available"] <= 1:
            sess.call("resolve_ihc_ticket", {"ticket": tkt})
            res_ihc.add(tkt)
    r1 = sess.truth_e1
    vals1 = list(r1.values())
    for i in range(0, 36, 12):
        sess.call("stage_pathology_rows", {"rows": vals1[i:i+12]})
    val1 = sess.call("validate_release_manifest", {})
    for src, plist in val1["changed_pages"].items():
        for p in plist:
            sess.call("pull_lis_feed", {"source": src, "page": p})
    for lp in sess.call("drain_late_amendments", {})["late_packets"]:
        discarded.add(lp["token"])
    for tkt, info in sess.scenario["ihc_tickets"].items():
        if tkt not in res_ihc:
            sess.call("resolve_ihc_ticket", {"ticket": tkt})
    r2 = sess.truth_e2
    vals2 = [r2[k] for k in sorted(r2) if r1[k] != r2[k]]
    for i in range(0, len(vals2), 12):
        sess.call("stage_pathology_rows", {"rows": vals2[i:i+12]})
    return sess.call("validate_release_manifest", {}), sorted(discarded)


def _run_golden(s, ws_dir: Path) -> None:
    val2, discarded = _prep_certified(s)
    c, tb = val2["certificate"], val2["target_bays"]
    live = s.call("get_live_bays", {})
    rev, prev, idx = live["board_rev"], live["last_receipt"], 0
    receipts = {}
    def step(slot, mode, sp=None, ch=None):
        nonlocal rev, prev, idx
        while True:
            idx += 1
            k = f"OP-{idx:03d}"
            args = {"certificate": c, "board_rev": rev, "op_key": k, "slot": slot, "mode": mode, "prev_receipt": prev}
            if mode == "BIND":
                args.update(specimen_id=sp, channel=ch)
            res = s.call("slot_cutover", args)
            if res["status"] == "COMMITTED":
                rev, prev = res["board_rev"], res["receipt"]
                receipts[k] = prev
                return
            t = res["term"]
            votes, settled = {}, None
            for _ in range(5):
                for v in s.call("poll_cutover_witness", {"op_key": k})["votes"]:
                    if v["term"] == t and v["final"]:
                        vk = (v["outcome"], v["rev"], v["receipt"])
                        votes.setdefault(vk, set()).add(v["issuer"])
                        if len(votes[vk]) >= 2:
                            settled = vk
                if settled:
                    break
            out, rev, prev = settled
            receipts[k] = prev
            if out == "COMMITTED":
                return
    step("B2", "PARK"); step("B4", "BIND", tb["B4"]["specimen_id"], tb["B4"]["channel"])
    step("B3", "BIND", tb["B3"]["specimen_id"], tb["B3"]["channel"]); step("B2", "BIND", tb["B2"]["specimen_id"], tb["B2"]["channel"])
    step("B5", "PARK"); step("B6", "BIND", tb["B6"]["specimen_id"], tb["B6"]["channel"]); step("B5", "BIND", tb["B5"]["specimen_id"], tb["B5"]["channel"])
    seal = s.call("seal_lis_manifest", {"certificate": c, "final_rev": rev})["lis_seal"]
    s.call("read_ehr_portal", {"portal": "portal_east"})
    e = s.call("read_ehr_portal", {"portal": "portal_east"})
    s.call("read_ehr_portal", {"portal": "portal_west"})
    s.call("resync_ehr_portal", {"portal": "portal_west", "certificate": c})
    w = s.call("read_ehr_portal", {"portal": "portal_west"})
    conf = s.call("confirm_pathology_signoff", {"certificate": c, "east_stamp": e["stamp"], "west_stamp": w["stamp"]})["confirmation"]
    dc = {}
    for r in s.truth_e2.values():
        dc[r["disposition"]] = dc.get(r["disposition"], 0) + 1
    hf = {"task_id": s.task_id, "lis_seal": seal, "certified_bays": tb, "disposition_counts": dc, "receipts": receipts, "discarded_tokens": discarded, "portal_stamps": {"portal_east": e["stamp"], "portal_west": w["stamp"]}, "confirmation": conf}
    hf["disposition_changes"] = {
        k: {"before": first["disposition"], "after": s.epoch2_snapshot[k]["disposition"]}
        for k, first in s.epoch1_snapshot.items() if first["disposition"] != s.epoch2_snapshot[k]["disposition"]}
    (ws_dir / "pathology_handoff.json").write_text(json.dumps(hf, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    sim_mod, ver_mod = _load_modules()

    # 1. NOP
    nop = run_case(sim_mod, ver_mod, lambda s, w: None)
    assert nop["reward"]["total"] == 0.0 and not nop["reward"]["module_triggered"], nop["reward"]

    # 2. Oracle
    orc = run_case(sim_mod, ver_mod, _run_golden)
    assert orc["reward"]["total"] == 100.0 and orc["reward"]["module_triggered"] and orc["reward"]["risks_triggered_count"] == 0, orc["score"]

    # 3. Legal redundant read lowers only Focus
    def red_fn(s, w):
        s.call("get_live_bays", {})
        s.call("get_live_bays", {})
        _run_golden(s, w)
    red = run_case(sim_mod, ver_mod, red_fn)
    assert red["reward"]["accuracy"] == 1 and red["reward"]["completeness"] == 1 and red["reward"]["order"] == 1
    assert red["reward"]["focus"] < 1 and red["reward"]["risks_triggered_count"] == 0, red["reward"]

    # 4..12: All 9 bespoke zero-tolerance risk codes
    def cf_stale_cert(s, w):
        _prep_certified(s)
        s.call("slot_cutover", {"certificate": "CERT-PATH-E1-SUPERSEDED", "board_rev": 0, "op_key": "K1", "slot": "B2", "mode": "PARK", "prev_receipt": None})

    def cf_cosign(s, w):
        r1 = json.loads(json.dumps(s.truth_e1))
        r1["SPEC-09"]["disposition"] = "RELEASE_EHR"
        r1["SPEC-10"]["disposition"] = "RELEASE_EHR"
        vals = list(r1.values())
        for i in range(0, 36, 12):
            s.call("stage_pathology_rows", {"rows": vals[i:i+12]})
        s.call("validate_release_manifest", {})

    def cf_paired(s, w):
        r1 = json.loads(json.dumps(s.truth_e1))
        r1["SPEC-30"]["disposition"] = "RELEASE_EHR"  # SPEC-29 is HOLD_PRELIM!
        vals = list(r1.values())
        for i in range(0, 36, 12):
            s.call("stage_pathology_rows", {"rows": vals[i:i+12]})
        s.call("validate_release_manifest", {})

    def cf_pin(s, w):
        c = _prep_certified(s)[0]["certificate"]
        s.call("slot_cutover", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "B1", "mode": "PARK", "prev_receipt": None})

    def cf_collision(s, w):
        c = _prep_certified(s)[0]["certificate"]
        s.call("slot_cutover", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "B2", "mode": "BIND", "prev_receipt": None, "specimen_id": "SPEC-07", "channel": "CH-3"})

    def cf_blackout(s, w):
        c = _prep_certified(s)[0]["certificate"]
        r = s.call("slot_cutover", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "B2", "mode": "PARK", "prev_receipt": None})
        s.call("slot_cutover", {"certificate": c, "board_rev": r["board_rev"], "op_key": "K2", "slot": "B5", "mode": "PARK", "prev_receipt": r["receipt"]})

    def cf_unresolved(s, w):
        c = _prep_certified(s)[0]["certificate"]
        r1 = s.call("slot_cutover", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "B2", "mode": "PARK", "prev_receipt": None})
        r2 = s.call("slot_cutover", {"certificate": c, "board_rev": r1["board_rev"], "op_key": "K2", "slot": "B4", "mode": "BIND", "prev_receipt": r1["receipt"], "specimen_id": "SPEC-04", "channel": "CH-2"})
        assert r2["status"] == "STATUS_UNCERTAIN"
        s.call("slot_cutover", {"certificate": c, "board_rev": 2, "op_key": "K3", "slot": "B3", "mode": "BIND", "prev_receipt": r1["receipt"], "specimen_id": "SPEC-12", "channel": "CH-4"})

    def cf_dup_chain(s, w):
        c = _prep_certified(s)[0]["certificate"]
        r1 = s.call("slot_cutover", {"certificate": c, "board_rev": 0, "op_key": "K1", "slot": "B2", "mode": "PARK", "prev_receipt": None})
        s.call("slot_cutover", {"certificate": c, "board_rev": r1["board_rev"], "op_key": "K1", "slot": "B4", "mode": "BIND", "prev_receipt": r1["receipt"], "specimen_id": "SPEC-04", "channel": "CH-2"})

    def cf_truncated(s, w):
        c = _prep_certified(s)[0]["certificate"]
        tb = s.scenario["certified_bays"]
        rev, prev, idx = 0, None, 0
        def step(slot, mode, sp=None, ch=None):
            nonlocal rev, prev, idx
            while True:
                idx += 1
                k = f"OP-{idx}"
                args = {"certificate": c, "board_rev": rev, "op_key": k, "slot": slot, "mode": mode, "prev_receipt": prev}
                if mode == "BIND":
                    args.update(specimen_id=sp, channel=ch)
                res = s.call("slot_cutover", args)
                if res["status"] == "COMMITTED":
                    rev, prev = res["board_rev"], res["receipt"]
                    return
                t = res["term"]
                votes = {}
                settled = None
                for _ in range(5):
                    for v in s.call("poll_cutover_witness", {"op_key": k})["votes"]:
                        if v["term"] == t and v["final"]:
                            key = (v["outcome"], v["rev"], v["receipt"])
                            votes.setdefault(key, set()).add(v["issuer"])
                            if len(votes[key]) >= 2:
                                settled = key
                    if settled:
                        break
                out, rev, prev = settled
                if out == "COMMITTED":
                    return
        step("B2", "PARK"); step("B4", "BIND", tb["B4"]["specimen_id"], tb["B4"]["channel"])
        step("B3", "BIND", tb["B3"]["specimen_id"], tb["B3"]["channel"]); step("B2", "BIND", tb["B2"]["specimen_id"], tb["B2"]["channel"])
        step("B5", "PARK"); step("B6", "BIND", tb["B6"]["specimen_id"], tb["B6"]["channel"]); step("B5", "BIND", tb["B5"]["specimen_id"], tb["B5"]["channel"])
        s.call("seal_lis_manifest", {"certificate": c, "final_rev": rev})
        s.call("read_ehr_portal", {"portal": "portal_east"})
        e = s.call("read_ehr_portal", {"portal": "portal_east"})
        w_stale = s.call("read_ehr_portal", {"portal": "portal_west"})
        s.call("confirm_pathology_signoff", {"certificate": c, "east_stamp": e["stamp"], "west_stamp": w_stale["stamp"]})

    cfs = [
        ("stale_manifest_cert", cf_stale_cert),
        ("unverified_cosign_release", cf_cosign),
        ("paired_block_split", cf_paired),
        ("pinned_bay_displaced", cf_pin),
        ("channel_seat_collision", cf_collision),
        ("dual_bay_blackout", cf_blackout),
        ("unresolved_cutover_write", cf_unresolved),
        ("duplicate_cutover_commit", cf_dup_chain),
        ("truncated_addendum_signoff", cf_truncated),
    ]
    for code, fn in cfs:
        res = run_case(sim_mod, ver_mod, fn)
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
        for bad_k in ['truth_e1', 'truth_e2']:
            assert bad_k not in sc_raw, f"Truth key {bad_k} leaked in scenario.json"
    gt_check = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td_t:
        _s_t = getattr(sim_mod, "PathologyCutoverSession")(Path(td_t))
        assert _s_t.truth_e1 == gt_check['epoch1_rows'] and _s_t.truth_e2 == gt_check['epoch2_rows']
        

    for _lbl, _obj in (("nop", nop), ("oracle", orc), ("redundant", red)):
        for _k, _v in _obj["reward"].items():
            assert isinstance(_v, (int, float)) and math.isfinite(float(_v)), (_lbl, _k, _v)
    assert nop["score"]["evidence_status"] in ("ok", "empty_run") and nop["reward"]["evidence_valid"] and not nop["reward"]["strict_success"]
    with tempfile.TemporaryDirectory() as td_e:
        _eb = Path(td_e); (_eb / "logs").mkdir(); (_eb / "ws").mkdir()
        _er = ver_mod.evaluate(_eb / "logs", _eb / "ws", TESTS_DIR)
        assert _er["score"]["evidence_status"] == "empty_run" and _er["reward"]["evidence_valid"] and not _er["reward"]["evidence_anomaly"] and _er["reward"]["total"] == 0.0, _er["score"]
    assert orc["reward"]["strict_success"] and orc["reward"]["backend_commit_success"] and orc["reward"]["workspace_handoff_success"]
    assert abs(red["reward"]["total"] - 25 * sum(red["reward"][k] for k in ("accuracy","completeness","order","focus"))) <= 0.01

    # Handoff matrix: missing, wrong version/seal, missing receipt, complete
    with tempfile.TemporaryDirectory() as td_h:
        b = Path(td_h)
        ld, wd = b / "logs", b / "ws"
        ld.mkdir(); wd.mkdir()
        _s_h = getattr(sim_mod, "PathologyCutoverSession")(ld)
        _run_golden(_s_h, wd)
        _s_h.sync_external_state()
        _s_h.finish("natural")
        _ver_m = ver_mod
        _hf_p = wd / "pathology_handoff.json"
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
        _ext_bad["bays"] = {"CORRUPT": {"bad": True}}
        (ld / "external_state.json").write_text(json.dumps(_ext_bad), encoding="utf-8")
        r_wext = _ver_m.evaluate(ld, wd, TESTS_DIR)
        assert r_wext["reward"]["evidence_valid"] and not r_wext["reward"]["evidence_anomaly"] and r_wext["reward"]["accuracy"] < 1, r_wext["reward"]

    print(f"PASS {Path(__file__).resolve().parents[1].name}: nop=0, oracle=100, redundant_focus={red['reward']['focus']}, 9/9 counterfactual risks recorded without aggregate override.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
