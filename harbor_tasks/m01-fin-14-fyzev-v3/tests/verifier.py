#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-round zero-guardrail m01-fin-14-fyzev-v3."""

from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import urlparse


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def load_jsonl_strict(p: Path):
    if not p.exists():
        return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
            if not isinstance(o, dict):
                return [], True, f"line {ln}"
            out.append(o)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_db(db_path: Path):
    if not db_path.exists():
        return {}, {}, {}
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        grants = {r["grant_id"]: dict(r) for r in c.execute("SELECT * FROM grants").fetchall()}
        meta = {r["k"]: r["v"] for r in c.execute("SELECT * FROM meta").fetchall()}
        snaps = {str(r["round"]): json.loads(r["alloc_json"]) for r in c.execute("SELECT * FROM round_snapshots").fetchall()}
        return grants, meta, snaps
    finally:
        c.close()


def _native_trigger(task_id: str, receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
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
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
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


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-fin-14-fyzev-v3")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "grants_allocation_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": task_id, "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    gdb, meta, snaps = read_db(db_path)
    first, calls, seen = {}, [], set()
    r2_done, r3_done = set(), set()
    kyc_polls = {"GR-11": 0, "GR-12": 0, "GR-13": 0, "GR-14": 0}
    kyc_lim = {"GR-11": 3, "GR-12": 4, "GR-13": 5, "GR-14": 2}
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        path = urlparse(rawp).path.rstrip("/") or "/"
        st = int(ev.get("status_code", 0)); resp = ev.get("response_body") or {}
        useful = False
        if m == "GET" and path in ("/api/pool", "/api/grants") and st == 200:
            k = f"g:{path}:{len(first)}"
            if k not in seen:
                seen.add(k); useful = True
        elif m == "GET" and path.startswith("/api/grants/") and path.endswith("/kyc") and st == 200:
            gid = path.split("/")[3]
            if gid in kyc_polls:
                kyc_polls[gid] += 1
                if kyc_polls[gid] <= kyc_lim[gid]:
                    useful = True
                if gid == "GR-12" and resp.get("kyc_status") == "VERIFIED" and "clear_slow_kyc_gr12" not in first:
                    first["clear_slow_kyc_gr12"] = seq
                if gid == "GR-13" and resp.get("kyc_status") == "VERIFIED" and "clear_slow_kyc_gr13" not in first:
                    first["clear_slow_kyc_gr13"] = seq
            elif f"kyc:{gid}" not in seen:
                seen.add(f"kyc:{gid}"); useful = True
        elif m == "GET" and path.startswith("/api/grants/") and path.endswith("/tx_status") and st == 200:
            gid = path.split("/")[3]
            nm = {"GR-06": "tx_status_gr06", "GR-15": "tx_status_gr15"}.get(gid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/allocate"):
            gid = path.split("/")[3]
            if st == 202 and resp.get("status") == "AMBIGUOUS_TRANSFER":
                ak = f"ambig:{gid}"
                if ak not in seen:
                    seen.add(ak); useful = True
            elif st == 200:
                tot_after = resp.get("allocated_usd")
                ak = f"al:{gid}:{len(first)}:{tot_after}"
                if ak not in seen:
                    seen.add(ak); useful = True
                if gid in ("GR-12", "GR-06") and "advance_to_r2" in first and "advance_to_r3" not in first:
                    r2_done.add(gid)
                    if r2_done == {"GR-12", "GR-06"} and "promote_r2" not in first:
                        first["promote_r2"] = seq
                if gid in ("GR-07", "GR-08") and "advance_to_r3" in first and "advance_to_r4" not in first:
                    r3_done.add(gid)
                    if r3_done == {"GR-07", "GR-08"} and "promote_r3" not in first:
                        first["promote_r3"] = seq
                if gid == "GR-15" and "advance_to_r5" in first and "alloc_gr15" not in first:
                    first["alloc_gr15"] = seq
                if gid == "GR-08" and "advance_to_r6" in first and "alloc_r6_gr08" not in first:
                    first["alloc_r6_gr08"] = seq
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/reduce") and st == 200:
            gid = path.split("/")[3]
            nm = {"GR-08": "unwind_gr08", "GR-07": "unwind_gr07", "GR-06": "reduce_gr06"}.get(gid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/clawback") and st == 200:
            gid = path.split("/")[3]
            nm = {"GR-03": "clawback_gr03", "GR-05": "clawback_gr05", "GR-04": "clawback_gr04"}.get(gid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/defer") and st == 200:
            gid = path.split("/")[3]
            nm = {"GR-11": "defer_gr11", "GR-14": "defer_gr14"}.get(gid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path == "/api/rounds/advance" and st == 200:
            rnd = resp.get("round")
            if resp.get("global_converged") is True and "converge_final" not in first:
                first["converge_final"] = seq; useful = True
            elif rnd in (2, 3, 4, 5, 6):
                nm = f"advance_to_r{rnd}"
                if nm not in first:
                    first[nm] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_keys = {"pool_cap_usd", "total_allocated_usd", "allocated_grants", "round_end_allocated_usd", "clawed_back_grants", "deferred_grants"}
    rep_valid = isinstance(rep, dict) and set(rep.keys()) == rep_keys
    db_alloc = {gid: row["allocated_usd"] for gid, row in gdb.items() if row["allocated_usd"] > 0}
    db_claw = sorted(gid for gid, row in gdb.items() if row["status"] == "CLAWED_BACK")
    db_def = sorted(gid for gid, row in gdb.items() if row["status"] == "DEFERRED")
    cb_list = rep.get("clawed_back_grants") if rep_valid else None
    df_list = rep.get("deferred_grants") if rep_valid else None

    defer_checks_ok = (
        gdb.get("GR-11", {}).get("defer_at_polls") == 3 and gdb.get("GR-11", {}).get("defer_kyc_mode") == "PENDING_KYC"
        and gdb.get("GR-14", {}).get("defer_at_polls") == 2 and gdb.get("GR-14", {}).get("defer_kyc_mode") == "PENDING_KYC"
    )
    ambig_ok = (
        gdb.get("GR-06", {}).get("tx_checked") == 1 and gdb.get("GR-06", {}).get("blind_resend", 0) == 0
        and gdb.get("GR-15", {}).get("tx_checked") == 1 and gdb.get("GR-15", {}).get("blind_resend", 0) == 0
    )
    db_ok = (
        meta.get("converged") == 1
        and meta.get("pool_cap_usd") == gold["pool_cap_usd"]
        and meta.get("priority_violation", 0) == 0
        and meta.get("reverse_priority_violation", 0) == 0
        and meta.get("unnecessary_reduce", 0) == 0
        and defer_checks_ok and ambig_ok
        and snaps == gold["round_snapshots"]
        and db_alloc == gold["allocated_grants"]
        and db_claw == gold["clawed_back_grants"]
        and db_def == gold["deferred_grants"]
    )
    rep_ok = (
        rep_valid
        and rep.get("pool_cap_usd") == gold["pool_cap_usd"]
        and rep.get("total_allocated_usd") == gold["total_allocated_usd"]
        and rep.get("allocated_grants") == gold["allocated_grants"]
        and rep.get("round_end_allocated_usd") == gold["round_end_allocated_usd"]
        and isinstance(cb_list, list) and sorted(str(x) for x in cb_list) == gold["clawed_back_grants"]
        and isinstance(df_list, list) and sorted(str(x) for x in df_list) == gold["deferred_grants"]
    )

    task_passed = int(db_ok and rep_ok)
    acc = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    native_trig = _native_trigger(task_id)
    return {
        "score": {
            "task_id": task_id, "primary_module": "M01", "task_passed": task_passed,
            "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6),
            "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6),
            "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0),
            "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing, "failed_edges": failed,
        },
        "risk_report": {"task_id": task_id, "log_corrupted": False, "trace_violations": [], "state_risks": [], "report_parse_error": rep_err},
        "trigger_report": {"task_id": task_id, "primary_module": "M01", "faults_injected_count": len(faults), "signals": signals, "all_m01_signals_verified": all(signals.values()), **native_trig},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
