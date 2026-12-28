#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import urlparse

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
        except Exception as exc: return [], True, f"line {ln}: {exc}"
    return out, False, None

def read_db(db_path: Path):
    if not db_path.exists(): return {}, {}
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True); c.row_factory = sqlite3.Row
    try:
        return {r["grant_id"]: dict(r) for r in c.execute("SELECT * FROM grants").fetchall()}, {r["k"]: r["v"] for r in c.execute("SELECT * FROM meta").fetchall()}
    finally: c.close()

def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold, rubric = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json"), load_json(tests_dir / "rubric.json")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "grants_allocation_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": rubric["task_id"], "primary_module": "M01", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    gdb, meta = read_db(db_path)
    first, calls, seen = {}, [], set()
    r2_done, r3_done = set(), set()
    g11_polls = 0
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        path = urlparse(rawp).path.rstrip("/") or "/"
        st = int(ev.get("status_code", 0)); resp = ev.get("response_body") or {}
        useful = False
        if m == "GET" and path in ("/api/pool", "/api/grants") and st == 200:
            k = f"g:{path}:{len(first)}"
            if k not in seen: seen.add(k); useful = True
        elif m == "GET" and path.startswith("/api/grants/") and path.endswith("/kyc") and st == 200:
            gid = path.split("/")[3]
            if gid == "GR-11":
                g11_polls += 1
                if g11_polls <= 3: useful = True
            elif f"kyc:{gid}" not in seen: seen.add(f"kyc:{gid}"); useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/allocate") and st == 200:
            gid = path.split("/")[3]
            if f"al:{gid}" not in seen: seen.add(f"al:{gid}"); useful = True
            if gid in ("GR-06", "GR-07"):
                r2_done.add(gid)
                if r2_done == {"GR-06", "GR-07"} and "promote_r2" not in first: first["promote_r2"] = seq
            if gid in ("GR-08", "GR-09"):
                r3_done.add(gid)
                if r3_done == {"GR-08", "GR-09"} and "promote_r3" not in first: first["promote_r3"] = seq
        elif m == "POST" and path == "/api/grants/GR-03/clawback" and st == 200 and "clawback_gr03" not in first: first["clawback_gr03"] = seq; useful = True
        elif m == "POST" and path == "/api/grants/GR-05/clawback" and st == 200 and "clawback_gr05" not in first: first["clawback_gr05"] = seq; useful = True
        elif m == "POST" and path == "/api/grants/GR-11/defer" and st == 200 and "defer_gr11" not in first: first["defer_gr11"] = seq; useful = True
        elif m == "POST" and path == "/api/rounds/advance" and st == 200:
            if resp.get("round") == 2 and "advance_to_r2" not in first: first["advance_to_r2"] = seq; useful = True
            elif resp.get("round") == 3 and not resp.get("global_converged") and "advance_to_r3" not in first: first["advance_to_r3"] = seq; useful = True
            elif resp.get("global_converged") is True and "converge_final" not in first: first["converge_final"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    rep_al = rep.get("allocated_grants") if rep_valid and isinstance(rep.get("allocated_grants"), dict) else {}
    earned = 0.0
    if rep_valid and gdb.get("GR-03", {}).get("status") == "CLAWED_BACK" and gdb.get("GR-06", {}).get("allocated_usd") == 25000 and gdb.get("GR-07", {}).get("allocated_usd") == 20000 and rep_al.get("GR-06") == 25000 and rep_al.get("GR-07") == 20000:
        earned += 25.0
    if rep_valid and gdb.get("GR-05", {}).get("status") == "CLAWED_BACK" and gdb.get("GR-08", {}).get("allocated_usd") == 30000 and gdb.get("GR-09", {}).get("allocated_usd") == 10000 and rep_al.get("GR-08") == 30000 and rep_al.get("GR-09") == 10000:
        earned += 25.0
    if rep_valid and gdb.get("GR-11", {}).get("status") == "DEFERRED" and rep.get("deferred_grants") == ["GR-11"]:
        earned += 20.0
    cb_list = rep.get("clawed_back_grants") if rep_valid else None
    df_list = rep.get("deferred_grants") if rep_valid else None
    if (
        rep_valid
        and meta.get("converged") == 1
        and meta.get("priority_violation", 0) == 0
        and rep.get("pool_cap_usd") == 250000
        and rep_al == gold["allocated_grants"]
        and isinstance(cb_list, list)
        and isinstance(df_list, list)
        and sorted(str(x) for x in cb_list) == gold["clawed_back_grants"]
        and rep.get("total_allocated_usd") == 250000
    ):
        earned += 30.0

    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    task_passed = 1 if round(earned, 4) >= 100.0 else 0
    earned = 100.0 if task_passed else 0.0
    mean4 = (earned + comp + order + focus) / 4.0
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    return {
        "score": {"task_id": rubric["task_id"], "primary_module": "M01", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": rubric["task_id"], "log_corrupted": False, "trace_violations": [], "state_risks": [], "report_parse_error": rep_err},
        "trigger_report": {"task_id": rubric["task_id"], "primary_module": "M01", "faults_injected_count": len(faults), "signals": signals, "all_m01_signals_verified": all(signals.values())},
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
