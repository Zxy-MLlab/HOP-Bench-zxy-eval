#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m08-fin-01."""
import argparse, json, sqlite3
from pathlib import Path

def load_log(p: Path):
    if not p.exists(): return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: rows.append(json.loads(ln))
        except Exception: return rows, True
    return rows, False

def evaluate(td: Path, ld: Path, db_p: Path, ws: Path):
    flow = json.loads((td / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((td / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_log(ld / "http_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M08", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"participated_in_time": None, "mechanism_triggered": None, "log_corrupted": True}}

    meta, cps = {}, {}
    if db_p.exists():
        with sqlite3.connect(db_p) as c:
            for k, v in c.execute("SELECT k, v FROM meta").fetchall(): meta[k] = v
            for sh, pay, dg in c.execute("SELECT shift, payload, digest FROM checkpoints").fetchall(): cps[sh] = (json.loads(pay), dg)

    rp = ws / "nostro_eod_reconciliation.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls, handoffs = {}, [], 0
    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        u = False
        if m == "GET" and path == "/api/nostro/opening" and st == 200:
            if "load_tokyo_opening" not in first: first["load_tokyo_opening"] = seq; u = True
        elif m == "GET" and path.startswith("/api/nostro/shift/") and st == 200:
            u = True
        elif m == "GET" and path == "/api/nostro/checkpoint/TOKYO" and st == 200:
            if "resume_london_checkpoint" not in first: first["resume_london_checkpoint"] = seq; u = True
        elif m == "GET" and path == "/api/nostro/checkpoint/LONDON" and st == 200:
            if "resume_newyork_checkpoint" not in first: first["resume_newyork_checkpoint"] = seq; u = True
        elif m == "POST" and path == "/api/nostro/handoff" and st == 200:
            handoffs += 1; u = True
            nm = {1: "handoff_tokyo", 2: "handoff_london", 3: "handoff_newyork"}.get(handoffs)
            if nm and nm not in first: first[nm] = seq
        elif m == "POST" and path == "/api/nostro/finalize" and st == 200:
            if "finalize_nostro_eod" not in first: first["finalize_nostro_eod"] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and meta.get("sealed") == "1"
                 and cps.get("NEW_YORK", (None, None))[0] == gold["final_balances_usd"]
                 and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M08", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"handoffs_completed": handoffs, "checkpoints_persisted": len(cps)},
        "trigger_report": {"primary_module": "M08", "checkpoints_reloaded": int("resume_london_checkpoint" in first) + int("resume_newyork_checkpoint" in first)},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = evaluate(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
