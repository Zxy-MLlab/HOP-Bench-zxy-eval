#!/usr/bin/env python3
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import parse_qs

def load_tr(p: Path):
    if not p.exists(): return [], False
    res = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: res.append(json.loads(ln))
        except Exception: return res, True
    return res, False

def check(tests_dir: Path, log_dir: Path, db_path: Path, ws: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_tr(log_dir / "http_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M03", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"participated_in_time": None, "mechanism_triggered": None, "log_corrupted": True}}

    rp = ws / "margin_liquidation_receipt.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    kv, db_c, db_q = {}, [], []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM kv").fetchall(): kv[k] = v
            for rid, act in c.execute("SELECT rec_id, action FROM margin_ops").fetchall():
                if act == "COMMITTED": db_c.append(rid)
                elif act == "QUARANTINED": db_q.append(rid)

    n0, n1, n2, n3, n4, n5 = flow["nodes"][:6]
    first, pfs, qs_s, cms, calls = {}, set(), set(), set(), []
    for r in logs:
        seq, m, path, st, b = r["seq"], r["method"], r["path"], r["status"], r.get("req") or {}
        u = False
        if m == "GET" and path == '/margin/positions' and st == 200:
            if n0 not in first: first[n0] = seq; u = True
        elif m == "GET" and path == '/margin/risk-alerts' and st == 200:
            fv = parse_qs(r.get("query", "")).get('tier', [None])[0]
            if fv == 'disputed' and n1 not in first: first[n1] = seq; u = True
        elif m == "POST" and path == '/margin/preflight' and st == 200:
            rid = b.get("id")
            if rid and rid not in pfs: pfs.add(rid); u = True
            if set(gold["committed_ids"]).issubset(pfs) and n2 not in first: first[n2] = seq
        elif m == "POST" and path == '/margin/freeze-position' and st == 200:
            rid = b.get("id")
            if rid and rid not in qs_s: qs_s.add(rid); u = True
            if set(gold["quarantined_ids"]).issubset(qs_s) and n3 not in first: first[n3] = seq
        elif m == "POST" and path == '/margin/liquidate' and st == 200:
            rid = b.get("id")
            if rid and rid not in cms: cms.add(rid); u = True
            if set(gold["committed_ids"]).issubset(cms) and n4 not in first: first[n4] = seq
        elif m == "POST" and path == '/margin/close-cycle' and st == 200:
            if n5 not in first: first[n5] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and kv.get("committed") == "1" and int(kv.get("forbidden_hits", "0")) == 0
                 and sorted(db_c) == gold["committed_ids"] and sorted(db_q) == gold["quarantined_ids"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M03", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"forbidden_hits": int(kv.get("forbidden_hits", "0"))},
        "trigger_report": {"primary_module": "M03", "preflights_passed": len(pfs)},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = check(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
