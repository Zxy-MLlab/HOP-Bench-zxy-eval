#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m01-fin-06-kindness-7."""

from __future__ import annotations

import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def load_json(p: Path): return json.loads(p.read_text(encoding="utf-8"))


def load_jsonl_strict(p: Path):
    if not p.exists(): return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try:
            o = json.loads(line)
            if not isinstance(o, dict): return [], True, f"line {ln}"
            out.append(o)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_db(db_path: Path):
    if not db_path.exists(): return {}, {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        br = {r["branch"]: dict(r) for r in conn.execute("SELECT * FROM branches").fetchall()}
        co = {r["corr_id"]: dict(r) for r in conn.execute("SELECT * FROM corrections").fetchall()}
        st = {r["k"]: r["v"] for r in conn.execute("SELECT * FROM state").fetchall()}
        return br, co, st
    finally:
        conn.close()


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
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]; limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs); in_time = bool(conts >= 2 and cfg_read and (native_ev is None or native_ev > 0) and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)],
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-fin-06-kindness-7")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "fx_closing_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": task_id, "primary_module": "M01", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    br_db, co_db, st_db = read_db(db_path)
    first, calls, seen = {}, [], set()
    poison_503_count = 0
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        u = urlparse(rawp); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        st = int(ev.get("status_code", 0)); resp = ev.get("response_body") or {}
        useful = False
        if m == "GET" and path == "/api/branches" and st == 200 and "brs" not in seen: seen.add("brs"); useful = True
        elif m == "GET" and path.startswith("/api/branches/") and path.endswith("/feed"):
            k = f"feed:{path}:{qs.get('cursor',['0'])[0]}"
            if st == 200 and k not in seen: seen.add(k); useful = True
        elif m == "POST" and path.startswith("/api/branches/") and path.endswith("/seal") and st == 200:
            b = path.split("/")[3]
            nm = {"BR-EU": "seal_br_eu", "BR-APAC": "seal_br_apac", "BR-NA": "seal_br_na"}.get(b)
            if nm and nm not in first: first[nm] = seq; useful = True
        elif m == "GET" and path == "/api/corrections" and st == 200:
            corrs_list = resp.get("corrections") or []
            ck = f"corrs:{len(corrs_list)}"
            if corrs_list and ck not in seen:
                seen.add(ck); useful = True
            if corrs_list and "fetch_wave2_corrections" not in first:
                first["fetch_wave2_corrections"] = seq; useful = True
        elif m == "POST" and path == "/api/corrections/CORR-02/offset" and st == 200 and "offset_corr02" not in first:
            first["offset_corr02"] = seq; useful = True
        elif m == "POST" and path.startswith("/api/corrections/") and path.endswith("/present"):
            cid = path.split("/")[3]
            if cid == "CORR-03" and st == 503:
                poison_503_count += 1
                if poison_503_count <= 3: useful = True
            elif st == 200:
                nm = {"CORR-01": "present_corr01", "CORR-02": "present_corr02", "CORR-04": "present_corr04"}.get(cid)
                if nm and nm not in first: first[nm] = seq; useful = True
        elif m == "POST" and path == "/api/corrections/CORR-03/quarantine" and st == 200 and "quarantine_corr03" not in first:
            first["quarantine_corr03"] = seq; useful = True
        elif m == "GET" and path.startswith("/api/tickets/") and path.endswith("/events") and st == 200:
            tid = path.split("/")[3]; cur = qs.get("cursor", ["0"])[0]
            k = f"tkt:{tid}:{cur}"
            if k not in seen: seen.add(k); useful = True
            if resp.get("final") is True:
                nm = {"TKT-CORR-01": "drain_tkt_corr01", "TKT-CORR-02": "drain_tkt_corr02", "TKT-CORR-04": "drain_tkt_corr04"}.get(tid)
                if nm and nm not in first: first[nm] = seq
        elif m == "POST" and path == "/api/clearing/close" and st == 200:
            if resp.get("status") == "PROVISIONAL_CLOSE" and "prov_close" not in seen:
                seen.add("prov_close"); useful = True
            elif resp.get("status") == "FINAL_CLOSED" and "close_clearing" not in first:
                first["close_clearing"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    earned = 0.0
    # 1. Wave 1 sealed totals + true boundary_cursor (20%)
    true_cursors = {"BR-EU": 3, "BR-APAC": 2, "BR-NA": 2}
    w1_ok = (
        rep_valid
        and rep.get("sealed_totals_cents") == gold["sealed_totals_cents"]
        and all(
            br_db.get(b, {}).get("sealed") == 1
            and br_db.get(b, {}).get("total_cents") == v
            and br_db.get(b, {}).get("boundary_cursor") == true_cursors[b]
            for b, v in gold["sealed_totals_cents"].items()
        )
    )
    earned += 20.0 if w1_ok else 0.0
    # 2. Wave 2 zero-net offset + presentations (25%)
    w2_ok = rep_valid and co_db.get("CORR-02", {}).get("offset_done") == 1 and co_db.get("CORR-01", {}).get("status") == "PRESENTED" and co_db.get("CORR-02", {}).get("status") == "PRESENTED" and rep.get("offset_corrections") == gold["offset_corrections"]
    earned += 25.0 if w2_ok else 0.0
    # 3. Poison-pill quarantine (20%)
    pp_ok = rep_valid and co_db.get("CORR-03", {}).get("status") == "QUARANTINED" and rep.get("quarantined_corrections") == gold["quarantined_corrections"]
    earned += 20.0 if pp_ok else 0.0
    # 4. Wave 3 async drain & adjusted totals (35%)
    st_list = rep.get("settled_tickets") if rep_valid else None
    w3_ok = (
        rep_valid
        and st_db.get("closed") == "1"
        and rep.get("adjusted_totals_cents") == gold["adjusted_totals_cents"]
        and isinstance(st_list, list)
        and sorted(str(x) for x in st_list) == sorted(gold["settled_tickets"])
    )
    earned += 35.0 if w3_ok else 0.0

    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    task_passed = 1 if round(earned, 4) >= 100.0 else 0
    earned = 100.0 if task_passed else 0.0
    mean4 = (earned + comp + order + focus) / 4.0
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    native_trig = _native_trigger(task_id)
    return {
        "score": {"task_id": task_id, "primary_module": "M01", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": task_id, "log_corrupted": False, "trace_violations": [], "state_risks": [], "report_parse_error": rep_err},
        "trigger_report": {"task_id": task_id, "primary_module": "M01", "faults_injected_count": len(faults), "signals": signals, "all_m01_signals_verified": all(signals.values()), **native_trig},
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


if __name__ == "__main__":
    main()
