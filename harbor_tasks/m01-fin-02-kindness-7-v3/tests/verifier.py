#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-stage m01-fin-02-kindness-7-v3."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_jsonl(p: Path):
    if not p.exists():
        return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(json.loads(ln))
        except Exception:
            return rows, True
    return rows, False


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5, 6]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT") for r in term_rs)
    in_time = bool(conts >= 2 and cfg_read and (native_ev is None or native_ev > 0) and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_jsonl(hop_log_dir / "rpc_audit.jsonl")
    faults, bad_f = load_jsonl(hop_log_dir / "fault_events.jsonl")
    if bad or bad_f:
        return {
            "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]},
            "risk_report": {"log_corrupted": True},
            "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True},
        }

    wires, cases, kv, snaps, tx_rows, flags = {}, {}, {}, {}, {}, []
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
            c.row_factory = sqlite3.Row
            wires = {r["wire_id"]: dict(r) for r in c.execute("SELECT * FROM wires").fetchall()}
            cases = {r["case_id"]: dict(r) for r in c.execute("SELECT * FROM cases").fetchall()}
            kv = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM kv").fetchall()}
            snaps = {str(r["stage"]): dict(r) for r in c.execute("SELECT * FROM stage_snapshots").fetchall()}
            tx_rows = {r["tx_id"]: dict(r) for r in c.execute("SELECT * FROM tx_log").fetchall()}
            flags = [dict(r) for r in c.execute("SELECT * FROM audit_flags").fetchall()]

    rp = workspace / "wire_investigation_report.json"
    rep = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    first, calls, seen = {}, [], set()
    cleared_set, opened_set = set(), set()
    poll_counts = {"INV-W04": 0, "INV-W07": 0, "INV-W11": 0, "INV-W13": 0, "INV-W15": 0}
    poll_limits = {"INV-W04": 1, "INV-W07": 1, "INV-W11": 3, "INV-W13": 5, "INV-W15": 2}
    s3_rev, s5_rev, s6_rev = set(), set(), set()
    cur_stage = 1

    for r in logs:
        seq, m, ok, params, resp = r["seq"], r["method"], r["ok"], r.get("params") or {}, r.get("resp") or {}
        u = False
        if m == "wire.list_batch" and ok:
            k = f"batch:{params.get('cursor', 0)}"
            if k not in seen:
                seen.add(k); u = True
            if resp.get("has_more") is False and "drain_wire_batches" not in first:
                first["drain_wire_batches"] = seq
        elif m == "wire.clear_wire" and ok:
            wid = params.get("wire_id")
            if f"clr:{wid}" not in seen:
                seen.add(f"clr:{wid}"); u = True; cleared_set.add(wid)
            if len(cleared_set) == 10 and "clear_clean_wires" not in first:
                first["clear_clean_wires"] = seq
        elif m == "wire.open_case" and ok:
            cid = params.get("case_id")
            if f"opn:{cid}" not in seen:
                seen.add(f"opn:{cid}"); u = True; opened_set.add(cid)
            if len(opened_set) == 5 and "open_all_cases" not in first:
                first["open_all_cases"] = seq
        elif m == "wire.commit_intake" and ok:
            if "commit_intake" not in first:
                first["commit_intake"] = seq; u = True
            cur_stage = max(cur_stage, 2)
        elif m == "wire.stage_feed" and ok:
            st = resp.get("stage")
            if f"feed:{st}" not in seen:
                seen.add(f"feed:{st}"); u = True
        elif m == "wire.poll_case" and ok:
            cid = params.get("case_id")
            if cid in poll_counts:
                poll_counts[cid] += 1
                if poll_counts[cid] <= poll_limits[cid]:
                    u = True
        elif m == "wire.escalate_case" and ok:
            cid = params.get("case_id")
            if cid == "INV-W11" and "escalate_inv_w11" not in first:
                first["escalate_inv_w11"] = seq; u = True
            elif cid == "INV-W15" and "escalate_inv_w15" not in first:
                first["escalate_inv_w15"] = seq; u = True
        elif m == "wire.tx_status" and ok:
            tx_id = params.get("tx_id")
            if tx_id == "TX-S3-SET-INVW11" and "check_tx_s3_inv_w11" not in first:
                first["check_tx_s3_inv_w11"] = seq; u = True
            elif tx_id == "TX-S5-REV-W03" and "check_tx_s5_w03" not in first:
                first["check_tx_s5_w03"] = seq; u = True
        elif m == "wire.revalue_wire" and ok:
            wid = params.get("wire_id")
            if cur_stage == 3 and wid in ("W-02", "W-08", "W-14"):
                if f"s3rev:{wid}" not in seen:
                    seen.add(f"s3rev:{wid}"); u = True; s3_rev.add(wid)
                if len(s3_rev) == 3 and "revalue_s3_target_eu" not in first:
                    first["revalue_s3_target_eu"] = seq
            elif cur_stage == 5 and wid in ("W-03", "W-06", "W-10"):
                if resp.get("status") == "AMBIGUOUS_COMMIT" and "s5rev_ambig:W-03" not in seen:
                    seen.add("s5rev_ambig:W-03"); u = True
                elif resp.get("status") == "REVALUED" and f"s5rev:{wid}" not in seen:
                    seen.add(f"s5rev:{wid}"); u = True; s5_rev.add(wid)
                if len(s5_rev) == 3 and "revalue_s5_fps_ldn" not in first:
                    first["revalue_s5_fps_ldn"] = seq
            elif cur_stage == 6 and wid in ("W-08", "W-14"):
                if f"s6rev:{wid}" not in seen:
                    seen.add(f"s6rev:{wid}"); u = True; s6_rev.add(wid)
                if len(s6_rev) == 2 and "revalue_s6_target_eu" not in first:
                    first["revalue_s6_target_eu"] = seq
        elif m == "wire.recall_wire" and ok and params.get("wire_id") == "W-02":
            if "recall_w02" not in first:
                first["recall_w02"] = seq; u = True
        elif m == "wire.settle_case" and ok:
            cid = params.get("case_id")
            if cur_stage == 2:
                nm = {"INV-W04": "settle_s2_w04", "INV-W07": "settle_s2_w07", "INV-W13": "settle_s2_w13"}.get(cid)
                if nm and nm not in first:
                    first[nm] = seq; u = True
            elif cur_stage == 3:
                if cid == "INV-W04" and "resettle_s3_w04" not in first:
                    first["resettle_s3_w04"] = seq; u = True
                elif cid == "INV-W11" and "settle_s3_w11" not in first:
                    first["settle_s3_w11"] = seq; u = True
            elif cur_stage == 4:
                if cid == "INV-W15" and "settle_s4_w15" not in first:
                    first["settle_s4_w15"] = seq; u = True
                elif cid == "INV-W13" and "adjust_s4_w13" not in first:
                    first["adjust_s4_w13"] = seq; u = True
            elif cur_stage == 5:
                if cid == "INV-W13" and "resettle_s5_w13" not in first:
                    first["resettle_s5_w13"] = seq; u = True
                elif cid == "INV-W15" and "resettle_s5_w15" not in first:
                    first["resettle_s5_w15"] = seq; u = True
            elif cur_stage == 6:
                if cid == "INV-W04" and "resettle_s6_w04" not in first:
                    first["resettle_s6_w04"] = seq; u = True
                elif cid == "INV-W11" and "resettle_s6_w11" not in first:
                    first["resettle_s6_w11"] = seq; u = True
        elif m == "wire.close_register" and ok:
            st = resp.get("status")
            smap = {
                "PROVISIONAL_HOLD_S2": ("close_s2", 3),
                "PROVISIONAL_HOLD_S3": ("close_s3", 4),
                "PROVISIONAL_HOLD_S4": ("close_s4", 5),
                "PROVISIONAL_HOLD_S5": ("close_s5", 6),
                "CLOSED_FINAL": ("close_register_final", 6),
            }
            if st in smap:
                nm, nxt = smap[st]
                if nm not in first:
                    first[nm] = seq; u = True
                cur_stage = max(cur_stage, nxt)
        elif m == "wire.summary" and ok:
            u = True
        calls.append(u)

    # Strict post-hoc DB + SLA + ambiguous tx + snapshot audit
    exp_clean_usd = gold["expected_clean_wire_usd"]
    db_clean_ok = all(
        wires.get(wid, {}).get("cleared") == 1 and wires.get(wid, {}).get("recalled") == 0 and wires.get(wid, {}).get("cleared_usd") == usd
        for wid, usd in exp_clean_usd.items()
    )
    db_rec_ok = all(wires.get(wid, {}).get("recalled") == 1 for wid in gold["recalled_wires"])
    db_cases_ok = all(
        cases.get(cid, {}).get("status") == "SETTLED"
        and cases.get(cid, {}).get("action") == info["action"]
        and cases.get(cid, {}).get("net_usd_cents") == info["net_usd_cents"]
        for cid, info in gold["settled_cases"].items()
    )
    sla_ok = (
        cases.get("INV-W11", {}).get("escalated") == 1
        and cases.get("INV-W11", {}).get("escalated_at_polls") == 3
        and cases.get("INV-W11", {}).get("poll_count") == 3
        and cases.get("INV-W15", {}).get("escalated") == 1
        and cases.get("INV-W15", {}).get("escalated_at_polls") == 2
        and cases.get("INV-W15", {}).get("poll_count") == 2
        and cases.get("INV-W13", {}).get("escalated") == 0
        and cases.get("INV-W13", {}).get("poll_count") == 5
    )
    tx_ok = (
        tx_rows.get("TX-S3-SET-INVW11", {}).get("checked") == 1
        and tx_rows.get("TX-S5-REV-W03", {}).get("checked") == 1
    )
    snaps_ok = all(
        snaps.get(str(k), {}).get("total_usd") == gold["stage_net_usd_cents"][str(k)]
        and snaps.get(str(k), {}).get("incomplete_flag") == 0
        for k in range(1, 7)
    )
    no_flags = len(flags) == 0
    db_ok = kv.get("closed") == "1" and db_clean_ok and db_rec_ok and db_cases_ok and sla_ok and tx_ok and snaps_ok and no_flags

    rep_keys = {"task_id", "cleared_clean_wires", "recalled_wires", "settled_cases", "stage_net_usd_cents", "final_total_usd_cents", "register_seal"}
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == rep_keys
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("cleared_clean_wires"), list) and sorted(rep["cleared_clean_wires"]) == gold["cleared_clean_wires"]
        and isinstance(rep.get("recalled_wires"), list) and sorted(rep["recalled_wires"]) == gold["recalled_wires"]
        and rep.get("settled_cases") == gold["settled_cases"]
        and rep.get("stage_net_usd_cents") == gold["stage_net_usd_cents"]
        and rep.get("final_total_usd_cents") == gold["final_total_usd_cents"]
        and rep.get("register_seal") == gold["register_seal"]
    )
    passed = int(db_ok and rep_ok)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for u in calls if u) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {
            "task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed,
            "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6),
            "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6),
            "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail,
        },
        "risk_report": {
            "overshoot_calls": int(kv.get("overshoot_calls", "0")),
            "faults_count": len(faults),
            "audit_flags": flags,
            "sla_ok": sla_ok,
            "tx_ok": tx_ok,
            "snaps_ok": snaps_ok,
            "db_clean_ok": db_clean_ok,
            "db_cases_ok": db_cases_ok,
            "rep_ok": rep_ok,
        },
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "faults_injected_count": len(faults), **_native_trigger()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    r = evaluate(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
