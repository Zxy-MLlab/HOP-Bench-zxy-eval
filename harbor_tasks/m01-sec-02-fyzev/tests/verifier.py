#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m01-sec-02-fyzev."""
import argparse, json, sqlite3
from pathlib import Path

def load_jsonl(p: Path):
    if not p.exists(): return [], False
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip(): continue
        try: rows.append(json.loads(line))
        except Exception: return rows, True
    return rows, False


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control", "mechanism_available": None, "mechanism_enabled": None,
            "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None,
            "trigger_count": None, "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False,
            "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False,
            "trigger_count": 0, "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 2 and cfg_read and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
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
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_jsonl(hop_log_dir / "http_audit.jsonl")
    if corrupted:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "total_http_calls": 0, "useful_http_calls": 0, "missing_nodes": list(flow["nodes"]), "failed_edges": list(flow["edges"])}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}

    rp = workspace / "identity_alert_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e: rep_err = str(e)

    kv, db_alloc, db_claw, db_def = {}, {}, [], []
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        try:
            for k, v in c.execute("SELECT k, v FROM kv").fetchall(): kv[k] = v
            for aid, al, cl, df in c.execute("SELECT app_id, allocated, clawed_back, deferred FROM apps").fetchall():
                if al > 0: db_alloc[aid] = al
                if cl: db_claw.append(aid)
                if df: db_def.append(aid)
        finally: c.close()

    first, seen_v, trans_polls, stall_polls, calls = {}, set(), 0, 0, []
    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        resp = r.get("resp") or {}
        useful = False
        if m == "GET" and path == "/api/register" and st == 200:
            useful = True
            if "read_register" not in first: first["read_register"] = seq
        elif m == "GET" and path.startswith("/api/items/") and path.endswith("/verify") and st == 200:
            aid = path.split("/")[3]
            if aid == "ALT-03":
                trans_polls += 1
                if trans_polls <= 3: useful = True
                if resp.get("status") == "VERIFIED" and "verify_transient_ok" not in first: first["verify_transient_ok"] = seq
            elif aid == "ALT-09":
                stall_polls += 1
                if stall_polls <= 3: useful = True
            elif aid not in seen_v:
                seen_v.add(aid); useful = True
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/allocate") and st == 200:
            useful = True
            if "alloc_round1" not in first and "verify_transient_ok" in first: first["alloc_round1"] = seq
        elif m == "POST" and path == "/api/items/ALT-09/defer" and st == 200:
            if "defer_stalled" not in first: first["defer_stalled"] = seq; useful = True
        elif m == "POST" and path == "/api/round/advance" and st == 200:
            rnd = resp.get("round"); useful = True
            if rnd == 2 and "advance_to_r2" not in first: first["advance_to_r2"] = seq
            elif rnd == 3 and "advance_to_r3" not in first: first["advance_to_r3"] = seq
            elif rnd == 4 and not resp.get("converged") and "advance_to_r4" not in first: first["advance_to_r4"] = seq
        elif m == "POST" and path == "/api/register/finalize" and st == 200:
            if "finalize_register" not in first: first["finalize_register"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    task_passed = int(
        rep_valid and kv.get("finalized") == "1" and kv.get("priority_violation", "0") == "0"
        and db_alloc == gold["allocated"] and sorted(db_claw) == gold["clawed_back"]
        and sorted(db_def) == gold["deferred"] and rep == gold
    )
    acc = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": task_passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(task_passed == 1 and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": flow["task_id"], "transient_polls": trans_polls, "stalled_polls": stall_polls, "priority_violation": kv.get("priority_violation") == "1"},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "total_calls": len(calls), **_hop_native_trigger()},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")

if __name__ == "__main__": main()
