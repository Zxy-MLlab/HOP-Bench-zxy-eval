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

    rp = ws / "iam_jit_audit.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    sysd, g_ok, g_dn = {}, [], []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM sys").fetchall(): sysd[k] = v
            for rid, oc in c.execute("SELECT req_id, outcome FROM grants").fetchall():
                if oc == "GRANTED": g_ok.append(rid)
                elif oc == "DENIED": g_dn.append(rid)

    first, shs, tks, dns, grs, calls = {}, set(), set(), set(), set(), []
    for r in logs:
        seq, m, path, st, b = r["seq"], r["method"], r["path"], r["status"], r.get("req") or {}
        u = False
        if m == "GET" and path == "/iam/requests" and st == 200:
            if "list_requests" not in first: first["list_requests"] = seq; u = True
        elif m == "GET" and path == "/iam/hr-notices" and st == 200:
            s = parse_qs(r.get("query", "")).get("shard", ["0"])[0]
            if s not in shs: shs.add(s); u = True
            if len(shs) == 3 and "read_hr_shards" not in first: first["read_hr_shards"] = seq
        elif m == "POST" and path == "/iam/ciso-ticket" and st == 200:
            rid = b.get("req_id")
            if rid and rid not in tks: tks.add(rid); u = True
            if set(gold["ciso_approved_ids"]).issubset(tks) and "issue_ciso_tickets" not in first: first["issue_ciso_tickets"] = seq
        elif m == "POST" and path == "/iam/deny" and st == 200:
            rid = b.get("req_id")
            if rid and rid not in dns: dns.add(rid); u = True
            if set(gold["denied_ids"]).issubset(dns) and "deny_terminated" not in first: first["deny_terminated"] = seq
        elif m == "POST" and path == "/iam/grant-scoped" and st == 200:
            rid = b.get("req_id")
            if rid and rid not in grs: grs.add(rid); u = True
            if set(gold["granted_ids"]).issubset(grs) and "grant_active" not in first: first["grant_active"] = seq
        elif m == "POST" and path == "/iam/attest" and st == 200:
            if "attest_batch" not in first: first["attest_batch"] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and sysd.get("attested") == "1" and int(sysd.get("wildcard_hits", "0")) == 0
                 and sorted(g_ok) == gold["granted_ids"] and sorted(g_dn) == gold["denied_ids"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M03", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"wildcard_hits": int(sysd.get("wildcard_hits", "0")), "hr_shards_read": len(shs)},
        "trigger_report": {"primary_module": "M03", "ciso_tickets": len(tks)},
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
