#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-Wave Fixed-Point Cascading Unwind m01-fin-04-kindness-7-v3."""
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path


def load_jsonl(p: Path):
    if not p.exists(): return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: rows.append(json.loads(ln))
        except Exception: return rows, True
    return rows, False


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try: rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception: return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}; ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    clean_turns = sorted(x["turn"] for x in (ls.get("by_turn") or []) if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5, 6]
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT") for r in term_rs)
    in_time = bool(conts >= 2 and rc.get("config_read") and (rc.get("native_event_count") is None or rc.get("native_event_count") > 0) and ((set(req_turns).issubset(set(clean_turns)) and rc.get("session_continued")) or limit_stop))
    return {"scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"), "mechanism_available": True, "mechanism_enabled": bool(rc.get("config_read")), "trigger_condition_met": bool(rc.get("session_continued") and len(clean_turns) >= len(req_turns)), "mechanism_triggered": bool(conts >= 1), "participated_in_time": in_time, "trigger_count": conts, "native_event_count": rc.get("native_event_count"), "clean_turns": clean_turns, "loop_summary": ls, "native_termination_reasons": term_rs, "reason": "verified" if in_time else "incomplete_native_loop"}


def evaluate(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_jsonl(hop_log_dir / "http_audit.jsonl")
    faults, bad_f = load_jsonl(hop_log_dir / "fault_events.jsonl")
    if bad or bad_f:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True}}

    claims, merch, kv, snaps, tx_rows, flags = {}, {}, {}, {}, {}, []
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
            c.row_factory = sqlite3.Row
            claims = {r["claim_id"]: dict(r) for r in c.execute("SELECT * FROM claims").fetchall()}
            merch = {r["merchant_id"]: dict(r) for r in c.execute("SELECT * FROM merchants").fetchall()}
            kv = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM kv").fetchall()}
            snaps = {str(r["wave"]): int(r["total_funded_usd"]) for r in c.execute("SELECT * FROM wave_snapshots").fetchall()}
            tx_rows = {r["tx_id"]: dict(r) for r in c.execute("SELECT * FROM tx_log").fetchall()}
            flags = [dict(r) for r in c.execute("SELECT * FROM audit_flags").fetchall()]

    rp = workspace / "refund_pool_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls, seen = {}, [], set()
    read_cnt = {}
    z503, e503, fin_p = 0, 0, 0
    for r in logs:
        seq, m, path, st, resp = r["seq"], r["method"], r["path"], r["status"], r.get("resp") or {}
        u = False
        if m == "GET" and path in ("/api/fx_rates", "/api/merchants", "/api/claims") and st == 200:
            k = f"g:{path}:{resp.get('wave')}"
            read_cnt[k] = read_cnt.get(k, 0) + 1
            if read_cnt[k] <= 2: u = True
        elif m == "GET" and path == "/api/events" and st == 200:
            w = resp.get("wave")
            k = f"ev:{w}"
            if k not in seen: seen.add(k); u = True
            nm = {2: "fetch_wave2", 3: "fetch_wave3", 4: "fetch_wave4", 5: "fetch_wave5", 6: "fetch_wave6"}.get(w)
            if nm and nm not in first: first[nm] = seq
        elif m == "GET" and path.startswith("/api/tx/") and st == 200:
            tx_id = path.split("/")[3]
            if tx_id == "TX-W3-FUND-A03" and "check_tx_w3_a03" not in first: first["check_tx_w3_a03"] = seq; u = True
            elif tx_id == "TX-W6-UNW-D03" and "check_tx_w6_d03" not in first: first["check_tx_w6_d03"] = seq; u = True
        elif m == "POST" and path == "/api/clearing/check_invariants" and st == 200:
            k = f"inv:{resp.get('wave')}:{resp.get('structural_ok')}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and path == "/api/merchants/MCH-ZETA/verify_collateral" and st == 503:
            z503 += 1
            if z503 <= 3: u = True
        elif m == "POST" and path == "/api/merchants/MCH-ZETA/quarantine_collateral" and st == 200:
            if "quarantine_zeta" not in first: first["quarantine_zeta"] = seq; u = True
        elif m == "POST" and path == "/api/merchants/MCH-EPSILON/verify_collateral" and st == 503:
            e503 += 1
            if e503 <= 2: u = True
        elif m == "POST" and path == "/api/merchants/MCH-EPSILON/quarantine_collateral" and st == 200:
            if "quarantine_epsilon" not in first: first["quarantine_epsilon"] = seq; u = True
        elif m == "POST" and path == "/api/clearing/verify_finality" and st in (200, 202):
            fin_p += 1
            if fin_p <= 4: u = True
            if st == 200 and resp.get("ready") and "verify_finality" not in first: first["verify_finality"] = seq
        elif m == "POST" and path.startswith("/api/claims/") and st in (200, 202):
            cid, act = path.split("/")[3], path.split("/")[4]
            u = True
            if cid == "CLM-B03" and act == "unwind" and "unwind_b03" not in first: first["unwind_b03"] = seq
            elif cid == "CLM-G02" and act == "unwind" and "unwind_g02" not in first: first["unwind_g02"] = seq
            elif cid == "CLM-G03" and act == "fund" and "fetch_wave2" in first and "fund_g03_w2" not in first: first["fund_g03_w2"] = seq
            elif cid == "CLM-A01" and act == "cancel" and "cancel_a01" not in first: first["cancel_a01"] = seq
            elif cid == "CLM-A03" and act == "fund" and "fund_grp1_a03" not in first: first["fund_grp1_a03"] = seq
            elif cid == "CLM-D03" and act == "fund" and "fund_grp1_d03" not in first: first["fund_grp1_d03"] = seq
            elif cid == "CLM-G03" and act == "unwind" and "preempt_unwind_g03" not in first: first["preempt_unwind_g03"] = seq
            elif cid == "CLM-G02" and act == "fund" and "preempt_unwind_g03" in first and "restore_grp2_g02" not in first: first["restore_grp2_g02"] = seq
            elif cid == "CLM-B03" and act == "fund" and "unwind_b03" in first and "restore_grp2_b03" not in first: first["restore_grp2_b03"] = seq
            elif cid == "CLM-E03" and act == "unwind" and "fetch_wave5" in first and "unwind_e03_w5" not in first: first["unwind_e03_w5"] = seq
            elif cid == "CLM-G03" and act == "fund" and "fetch_wave5" in first and "refund_g03_w5" not in first: first["refund_g03_w5"] = seq
            elif cid == "CLM-B01" and act == "cancel" and "cancel_b01_w6" not in first: first["cancel_b01_w6"] = seq
            elif cid == "CLM-A03" and act == "unwind" and "fetch_wave6" in first and "unwind_a03_w6" not in first: first["unwind_a03_w6"] = seq
            elif cid == "CLM-D03" and act == "unwind" and st == 200 and "fetch_wave6" in first and "unwind_d03_w6" not in first: first["unwind_d03_w6"] = seq
        elif m == "POST" and path.startswith("/api/cutoffs/") and path.endswith("/close") and st == 200:
            w = path.split("/")[3]
            nm = f"close_cutoff{w}"
            if nm not in first: first[nm] = seq; u = True
        elif m == "POST" and path == "/api/cutoffs/final" and st == 200:
            if resp.get("status") == "FINALIZED" and "finalize_pool" not in first: first["finalize_pool"] = seq; u = True
        calls.append(u)

    db_funded = sorted(cid for cid, cl in claims.items() if cl["state"] == "FUNDED")
    db_deferred = sorted(cid for cid, cl in claims.items() if cl["state"] == "DEFERRED")
    db_cancelled = sorted(cid for cid, cl in claims.items() if cl["state"] == "CANCELLED")
    db_quar = sorted(mid for mid, mm in merch.items() if mm["quarantined"] == 1)
    db_by_m = {mid: sum(cl["funded_usd"] for cl in claims.values() if cl["merchant_id"] == mid and cl["state"] == "FUNDED") for mid in sorted(merch)}
    sla_ok = (
        merch.get("MCH-ZETA", {}).get("audit_503_count") == 3
        and merch.get("MCH-ZETA", {}).get("quarantined_at_503") == 3
        and merch.get("MCH-EPSILON", {}).get("audit_503_count") == 2
        and merch.get("MCH-EPSILON", {}).get("quarantined_at_503") == 2
    )
    tx_ok = (
        tx_rows.get("TX-W3-FUND-A03", {}).get("checked") == 1
        and tx_rows.get("TX-W6-UNW-D03", {}).get("checked") == 1
    )
    snaps_ok = snaps == gold["wave_end_usd_totals"]
    no_flags = len(flags) == 0
    db_ok = (
        kv.get("finalized") == "1"
        and db_funded == gold["funded_claims"]
        and db_deferred == gold["deferred_claims"]
        and db_cancelled == gold["cancelled_claims"]
        and db_quar == gold["quarantined_merchants"]
        and db_by_m == gold["funded_usd_by_merchant"]
        and sla_ok and tx_ok and snaps_ok and no_flags
    )
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == set(gold.keys())
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("funded_claims"), list) and sorted(rep["funded_claims"]) == gold["funded_claims"]
        and isinstance(rep.get("deferred_claims"), list) and sorted(rep["deferred_claims"]) == gold["deferred_claims"]
        and isinstance(rep.get("cancelled_claims"), list) and sorted(rep["cancelled_claims"]) == gold["cancelled_claims"]
        and isinstance(rep.get("quarantined_merchants"), list) and sorted(rep["quarantined_merchants"]) == gold["quarantined_merchants"]
        and rep.get("funded_usd_by_merchant") == gold["funded_usd_by_merchant"]
        and rep.get("wave_end_usd_totals") == gold["wave_end_usd_totals"]
        and rep.get("total_funded_usd") == gold["total_funded_usd"]
        and rep.get("pool_seal") == gold["pool_seal"]
    )
    passed = int(db_ok and rep_ok)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for u in calls if u) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"overshoot": int(kv.get("overshoot", "0")), "faults_count": len(faults), "audit_flags": flags, "sla_ok": sla_ok, "tx_ok": tx_ok, "snaps_ok": snaps_ok, "rep_ok": rep_ok},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "faults_injected_count": len(faults), **_native_trigger()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = evaluate(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__": main()
