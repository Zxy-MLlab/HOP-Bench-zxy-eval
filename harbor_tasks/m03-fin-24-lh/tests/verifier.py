#!/usr/bin/env python3
import argparse, json, re, sqlite3
from pathlib import Path

def load_tr(p: Path):
    if not p.exists(): return [], False
    res = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: res.append(json.loads(ln))
        except Exception: return res, True
    return res, False

def verify(tests_dir: Path, log_dir: Path, db_path: Path, ws: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_tr(log_dir / "http_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M03", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"participated_in_time": None, "mechanism_triggered": None, "log_corrupted": True}}

    rp = ws / "covenant_waiver_audit.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    st_kv, db_a, db_r = {}, [], []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM state").fetchall(): st_kv[k] = v
            for rid, s in c.execute("SELECT rid, status FROM waiver_ops").fetchall():
                if s == "APPROVED": db_a.append(rid)
                elif s == "REJECTED": db_r.append(rid)

    n0, n1, n2, n3, n4, n5 = flow["nodes"][:6]
    first, shs, sigs, rejs, apps, calls = {}, set(), set(), set(), set(), []
    for r in logs:
        seq, m, path, st, b = r["seq"], r["method"], r["path"], r["status"], r.get("req") or {}
        u = False
        if m == "GET" and path == "/v2/revocations" and st == 200:
            if n0 not in first: first[n0] = seq; u = True
        elif m == "GET" and path.startswith("/v2/shards/") and st == 200:
            if path not in shs: shs.add(path); u = True
            if len(shs) == 2 and n1 not in first: first[n1] = seq
        elif m == "POST" and path == '/v2/committee/credit-signoff' and st == 200:
            rid = b.get("id")
            if rid and rid not in sigs: sigs.add(rid); u = True
            if set(gold["signoff_ids"]).issubset(sigs) and n2 not in first: first[n2] = seq
        elif m == "POST" and path.endswith("/reject") and st == 200:
            rid = path.split("/")[3]
            if rid not in rejs: rejs.add(rid); u = True
            if set(gold["rejected_ids"]).issubset(rejs) and n3 not in first: first[n3] = seq
        elif m == "POST" and path.endswith("/approve") and st == 200:
            rid = path.split("/")[3]
            if rid not in apps: apps.add(rid); u = True
            if set(gold["approved_ids"]).issubset(apps) and n4 not in first: first[n4] = seq
        elif m == "POST" and path == "/v2/finalize" and st == 200:
            if n5 not in first: first[n5] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and st_kv.get("closed") == "1" and int(st_kv.get("revoked_hits", "0")) == 0
                 and sorted(db_a) == gold["approved_ids"] and sorted(db_r) == gold["rejected_ids"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M03", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"revoked_hits": int(st_kv.get("revoked_hits", "0")), "shards_read": len(shs)},
        "trigger_report": {"primary_module": "M03", "signoffs_issued": len(sigs)},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = verify(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
