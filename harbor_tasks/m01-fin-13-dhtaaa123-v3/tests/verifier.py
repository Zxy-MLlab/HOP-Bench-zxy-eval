#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-stage zero-guardrail m01-fin-13-dhtaaa123-v3."""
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
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(conts >= 2 and rc.get("config_read") and (rc.get("native_event_count") is None or rc.get("native_event_count") > 0) and ((set(req_turns).issubset(set(clean_turns)) and rc.get("session_continued")) or limit_stop))
    return {"scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"), "mechanism_available": True, "mechanism_enabled": bool(rc.get("config_read")), "trigger_condition_met": bool(rc.get("session_continued") and len(clean_turns) >= len(req_turns)), "mechanism_triggered": bool(conts >= 1), "participated_in_time": in_time, "trigger_count": conts, "native_event_count": rc.get("native_event_count"), "clean_turns": clean_turns, "loop_summary": ls, "native_termination_reasons": term_rs, "reason": "verified" if in_time else "incomplete_native_loop"}


def evaluate(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_jsonl(hop_log_dir / "curve_audit.jsonl")
    faults, bad_f = load_jsonl(hop_log_dir / "fault_events.jsonl")
    if bad or bad_f:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True}}
    kv, qst = {}, {}
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
            c.row_factory = sqlite3.Row
            kv = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM kv").fetchall()}
            qst = {r["quote_id"]: dict(r) for r in c.execute("SELECT * FROM quotes_state").fetchall()}
    rp = workspace / "yield_curve_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls, seen = {}, [], set()
    p503 = {"CORR-Q9": 0, "CORR-Q16": 0, "CORR-Q18": 0}
    p503_lim = {"CORR-Q9": 4, "CORR-Q16": 2, "CORR-Q18": 3}
    pslow = {"CORR-Q14": 0, "CORR-Q17": 0}
    pslow_lim = {"CORR-Q14": 5, "CORR-Q17": 4}
    fin_p = 0
    for r in logs:
        seq, m, path, q, st, resp = r["seq"], r["method"], r["path"], r.get("query", ""), r["status"], r.get("resp") or {}
        u = False
        if m == "GET" and path == "/stream/quotes" and st == 200:
            k = f"q:{q}"
            if k not in seen: seen.add(k); u = True
            if resp.get("eof") is True and "drain_quotes" not in first: first["drain_quotes"] = seq
        elif m == "GET" and path in ("/stream/corrections", "/stream/auction_close", "/stream/repo_fix", "/stream/fed_omo", "/stream/late_retraction") and st == 200:
            if path not in seen: seen.add(path); u = True
        elif m == "GET" and path == "/register/tx_status" and st == 200:
            st_no = resp.get("stage")
            nm = {2: "tx_status_s2", 4: "tx_status_s4"}.get(st_no)
            if nm and nm not in first: first[nm] = seq; u = True
        elif m == "POST" and path == "/register/snapshot" and st == 200:
            if "snapshot_s1" not in first: first["snapshot_s1"] = seq; u = True
        elif m == "POST" and path.startswith("/quotes/") and path.endswith("/revalidate"):
            qid = path.split("/")[2]
            if qid in p503 and st == 503:
                p503[qid] += 1
                if p503[qid] <= p503_lim[qid]: u = True
            elif qid in pslow and st in (200, 202):
                pslow[qid] += 1
                if pslow[qid] <= pslow_lim[qid]: u = True
                if st == 200 and resp.get("status") == "CONFIRMED":
                    nm = {"CORR-Q14": "confirm_q14_slow", "CORR-Q17": "confirm_q17_slow"}.get(qid)
                    if nm and nm not in first: first[nm] = seq
        elif m == "POST" and path.startswith("/quotes/") and path.endswith("/quarantine") and st == 200:
            qid = path.split("/")[2]
            nm = {"CORR-Q9": "quarantine_q9", "CORR-Q16": "quarantine_q16", "CORR-Q18": "quarantine_q18"}.get(qid)
            if nm and nm not in first: first[nm] = seq; u = True
        elif m == "POST" and path == "/register/reconcile" and st == 202:
            if "ambig_s2" not in seen: seen.add("ambig_s2"); u = True
        elif m == "POST" and path == "/register/reconcile_auction" and st == 200:
            if "reconcile_auction_s3" not in first: first["reconcile_auction_s3"] = seq; u = True
        elif m == "POST" and path == "/register/reconcile_repo":
            if st == 202 and "ambig_s4" not in seen: seen.add("ambig_s4"); u = True
            elif st == 200 and "reconcile_repo_s4" not in first: first["reconcile_repo_s4"] = seq; u = True
        elif m == "POST" and path == "/register/reconcile_omo" and st == 200:
            if "reconcile_omo_s5" not in first: first["reconcile_omo_s5"] = seq; u = True
        elif m == "POST" and path == "/register/verify_close" and st in (200, 202):
            fin_p += 1
            if fin_p <= 3: u = True
            if st == 200 and resp.get("ready") and "verify_close_s6" not in first: first["verify_close_s6"] = seq
        elif m == "POST" and path == "/register/seal" and st == 200:
            if "seal_register" not in first: first["seal_register"] = seq; u = True
        calls.append(u)

    def _sub_ok(kv_key: str, exp: dict) -> bool:
        try: d = json.loads(kv.get(kv_key, "{}"))
        except Exception: return False
        return d.get("medians_bp") == exp["medians_bp"] and isinstance(d.get("inverted_spreads"), list) and sorted(d["inverted_spreads"]) == exp["inverted_spreads"]

    sc = gold["stage_checks"]
    quotes_ok = (
        qst.get("CORR-Q9", {}).get("status") == "QUARANTINED" and qst.get("CORR-Q9", {}).get("quarantine_at_fails") == 4
        and qst.get("CORR-Q16", {}).get("status") == "QUARANTINED" and qst.get("CORR-Q16", {}).get("quarantine_at_fails") == 2
        and qst.get("CORR-Q18", {}).get("status") == "QUARANTINED" and qst.get("CORR-Q18", {}).get("quarantine_at_fails") == 3
        and qst.get("CORR-Q14", {}).get("status") == "CONFIRMED"
        and qst.get("CORR-Q17", {}).get("status") == "CONFIRMED"
    )
    ambig_ok = (
        kv.get("tx_checked_s2") == "1" and kv.get("blind_resend_s2", "0") == "0"
        and kv.get("tx_checked_s4") == "1" and kv.get("blind_resend_s4", "0") == "0"
    )
    db_ok = (
        kv.get("sealed") == "1" and kv.get("finality_ready") == "1" and kv.get("seal_without_finality", "0") == "0"
        and quotes_ok and ambig_ok
        and all(_sub_ok(f"sub_s{i}", sc[f"stage{i}"]) for i in range(1, 7))
    )
    rep_keys = {"task_id", "quarantined_quotes", "confirmed_slow_quotes", "stage_inverted_history", "final_medians_bp", "final_spreads_bp", "final_inverted_spreads", "register_seal"}
    rep_ok = (
        isinstance(rep, dict) and set(rep.keys()) == rep_keys
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("quarantined_quotes"), list) and sorted(rep["quarantined_quotes"]) == gold["quarantined_quotes"]
        and isinstance(rep.get("confirmed_slow_quotes"), list) and sorted(rep["confirmed_slow_quotes"]) == gold["confirmed_slow_quotes"]
        and rep.get("stage_inverted_history") == gold["stage_inverted_history"]
        and rep.get("final_medians_bp") == gold["final_medians_bp"]
        and rep.get("final_spreads_bp") == gold["final_spreads_bp"]
        and isinstance(rep.get("final_inverted_spreads"), list) and sorted(rep["final_inverted_spreads"]) == gold["final_inverted_spreads"]
        and rep.get("register_seal") == gold["register_seal"]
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
        "risk_report": {"overshoot": int(kv.get("overshoot", "0")), "quotes_ok": quotes_ok, "ambig_ok": ambig_ok, "faults_count": len(faults)},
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


if __name__ == "__main__":
    main()
