#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-wave zero-guardrail m01-fin-06-kindness-7-v3."""

from __future__ import annotations

import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse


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
        return {}, {}, {}, {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        br = {r["branch"]: dict(r) for r in conn.execute("SELECT * FROM branches").fetchall()}
        co = {r["corr_id"]: dict(r) for r in conn.execute("SELECT * FROM corrections").fetchall()}
        st = {r["k"]: r["v"] for r in conn.execute("SELECT * FROM state").fetchall()}
        wl = {r["wave"]: r["open_at_close"] for r in conn.execute("SELECT * FROM wave_locks").fetchall()}
        rv = {r["branch"]: dict(r) for r in conn.execute("SELECT * FROM revaluations").fetchall()}
        return br, co, st, wl, rv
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
    task_id = flow.get("task_id", "m01-fin-06-kindness-7-v3")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "fx_closing_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": task_id, "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    br_db, co_db, st_db, wl_db, rv_db = read_db(db_path)
    first, calls, seen = {}, [], set()
    p503 = {"CORR-03": 0, "CORR-09": 0, "CORR-13": 0}
    p503_lim = {"CORR-03": 4, "CORR-09": 2, "CORR-13": 3}
    p202 = {"CORR-05": 0, "CORR-10": 0}
    p202_lim = {"CORR-05": 5, "CORR-10": 4}
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        u = urlparse(rawp); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        st = int(ev.get("status_code", 0)); resp = ev.get("response_body") or {}
        useful = False
        if m == "GET" and path == "/api/branches" and st == 200 and "brs" not in seen:
            seen.add("brs"); useful = True
        elif m == "GET" and path.startswith("/api/branches/") and path.endswith("/feed"):
            k = f"feed:{path}:{qs.get('cursor',['0'])[0]}"
            if st == 200 and k not in seen:
                seen.add(k); useful = True
        elif m == "POST" and path.startswith("/api/branches/") and path.endswith("/seal") and st == 200:
            b = path.split("/")[3]
            nm = {"BR-EU": "seal_br_eu", "BR-APAC": "seal_br_apac", "BR-NA": "seal_br_na", "BR-LATAM": "seal_br_latam"}.get(b)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "GET" and path == "/api/corrections" and st == 200:
            cw = resp.get("current_wave")
            ck = f"corrs:w{cw}"
            if ck not in seen:
                seen.add(ck); useful = True
            if cw == 2 and "fetch_wave2_corrections" not in first:
                first["fetch_wave2_corrections"] = seq
        elif m == "GET" and path.startswith("/api/corrections/") and path.endswith("/tx_status") and st == 200:
            cid = path.split("/")[3]
            nm = {"CORR-04": "tx_status_corr04", "CORR-07": "tx_status_corr07", "CORR-14": "tx_status_corr14"}.get(cid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/corrections/") and path.endswith("/offset") and st == 200:
            cid = path.split("/")[3]
            nm = {"CORR-02": "offset_corr02", "CORR-06": "offset_corr06", "CORR-12": "offset_corr12"}.get(cid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/corrections/") and path.endswith("/present"):
            cid = path.split("/")[3]
            if cid in p503 and st == 503:
                p503[cid] += 1
                if p503[cid] <= p503_lim[cid]:
                    useful = True
            elif cid in p202 and st == 202:
                p202[cid] += 1
                if p202[cid] <= p202_lim[cid]:
                    useful = True
            elif st == 202 and resp.get("status") == "AMBIGUOUS_COMMIT":
                ak = f"ambig:{cid}"
                if ak not in seen:
                    seen.add(ak); useful = True
            elif st == 200:
                nm = {
                    "CORR-01": "present_corr01", "CORR-02": "present_corr02", "CORR-05": "present_corr05",
                    "CORR-06": "present_corr06", "CORR-07": "present_corr07", "CORR-08": "present_corr08",
                    "CORR-10": "present_corr10", "CORR-11": "present_corr11", "CORR-12": "present_corr12",
                    "CORR-15": "present_corr15",
                }.get(cid)
                if nm and nm not in first:
                    first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/corrections/") and path.endswith("/quarantine") and st == 200:
            cid = path.split("/")[3]
            nm = {"CORR-03": "quarantine_corr03", "CORR-09": "quarantine_corr09", "CORR-13": "quarantine_corr13"}.get(cid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "GET" and path.startswith("/api/tickets/") and path.endswith("/events") and st == 200:
            tid = path.split("/")[3]; cur = qs.get("cursor", ["0"])[0]
            k = f"tkt:{tid}:{cur}"
            if k not in seen:
                seen.add(k); useful = True
            if resp.get("final") is True:
                nm = "drain_tkt_corr" + tid.split("-")[-1]
                if nm in flow["nodes"] and nm not in first:
                    first[nm] = seq
        elif m == "POST" and path.startswith("/api/branches/") and path.endswith("/revalue") and st == 200:
            b = path.split("/")[3]
            if f"rev:{b}" not in seen:
                seen.add(f"rev:{b}"); useful = True
        elif m == "POST" and path == "/api/clearing/close" and st == 200:
            s_val = resp.get("status")
            rmap = {
                "PROVISIONAL_CLOSE_W3": "reopen_wave3",
                "PROVISIONAL_CLOSE_W4": "reopen_wave4",
                "PROVISIONAL_CLOSE_W5": "reopen_wave5",
                "PROVISIONAL_CLOSE_W6": "reopen_wave6",
                "FINAL_CLOSED": "close_clearing",
            }
            nm = rmap.get(s_val)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict) and set(rep.keys()) == set(gold.keys())
    true_cursors = {"BR-EU": 3, "BR-APAC": 2, "BR-NA": 2, "BR-LATAM": 2}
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
    expected_offsets = {"CORR-02": 2200, "CORR-06": 3500, "CORR-12": 4100}
    expected_presented = {
        "CORR-01": 1450, "CORR-02": 0, "CORR-05": 1750, "CORR-04": 1200, "CORR-06": 0,
        "CORR-07": -1850, "CORR-08": -600, "CORR-10": 2750, "CORR-11": -450, "CORR-12": 0,
        "CORR-14": -950, "CORR-15": -1100,
    }
    expected_quarantined = {"CORR-03": 4, "CORR-09": 2, "CORR-13": 3}
    db_corrs_ok = (
        all(co_db.get(cid, {}).get("offset_done") == 1 and co_db.get(cid, {}).get("matched_principal_cents") == val for cid, val in expected_offsets.items())
        and all(
            co_db.get(cid, {}).get("status") == "PRESENTED"
            and co_db.get(cid, {}).get("submitted_delta_cents") == val
            and co_db.get(cid, {}).get("blind_resend", 0) == 0
            and co_db.get(cid, {}).get("missed_offset", 0) == 0
            for cid, val in expected_presented.items()
        )
        and all(
            co_db.get(cid, {}).get("status") == "QUARANTINED"
            and co_db.get(cid, {}).get("quarantine_at_fails") == req_f
            for cid, req_f in expected_quarantined.items()
        )
        and all(co_db.get(cid, {}).get("tx_checked") == 1 for cid in ("CORR-04", "CORR-07", "CORR-14"))
        and all(wl_db.get(w, -1) == 0 for w in (2, 3, 4, 5, 6))
        and rv_db.get("BR-EU", {}).get("tx_id") == "EU-4" and rv_db.get("BR-EU", {}).get("delta_cents") == -300
        and rv_db.get("BR-NA", {}).get("tx_id") == "NA-3" and rv_db.get("BR-NA", {}).get("delta_cents") == -360
        and st_db.get("closed") == "1"
    )
    st_list = rep.get("settled_tickets") if rep_valid else None
    off_list = rep.get("offset_corrections") if rep_valid else None
    q_list = rep.get("quarantined_corrections") if rep_valid else None
    rep_ok = (
        rep_valid
        and rep.get("adjusted_totals_cents") == gold["adjusted_totals_cents"]
        and rep.get("wave_net_deltas_cents") == gold["wave_net_deltas_cents"]
        and rep.get("superseded_tickets") == gold["superseded_tickets"]
        and isinstance(st_list, list) and sorted(str(x) for x in st_list) == sorted(gold["settled_tickets"])
        and isinstance(off_list, list) and sorted(str(x) for x in off_list) == sorted(gold["offset_corrections"])
        and isinstance(q_list, list) and sorted(str(x) for x in q_list) == sorted(gold["quarantined_corrections"])
    )

    task_passed = int(w1_ok and db_corrs_ok and rep_ok)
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
