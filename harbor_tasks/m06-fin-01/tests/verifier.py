#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m06-fin-01."""
import argparse, json, sqlite3
from pathlib import Path

PRE_IDS = {"CLR-103", "CLR-106"}
POST_IDS = {"CLR-105", "CLR-108"}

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
        return {"score": {"task_id": flow["task_id"], "primary_module": "M06", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"participated_in_time": None, "mechanism_triggered": None, "log_corrupted": True}}

    meta, commits = {}, {}
    if db_p.exists():
        with sqlite3.connect(db_p) as c:
            for k, v in c.execute("SELECT k, v FROM meta").fetchall(): meta[k] = v
            for tx, cnt in c.execute("SELECT tx_id, commit_count FROM commits").fetchall(): commits[tx] = cnt

    rp = ws / "clearing_2pc_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, res_set, pre_seen, pre_ok, post_seen, post_chk, ok_ids, calls = {}, set(), set(), set(), set(), set(), set(), []
    for r in logs:
        seq, m, path, st, b = r["seq"], r["method"], r["path"], r["status"], r.get("req") or {}
        u = False
        if m == "GET" and path == "/api/clearing/batch" and st == 200:
            if "fetch_clearing_batch" not in first: first["fetch_clearing_batch"] = seq; u = True
        elif m == "POST" and path == "/api/clearing/reserve" and st == 200:
            tx = b.get("tx_id")
            if tx and tx not in res_set: res_set.add(tx); u = True
            if set(gold["settled_tx_ids"]).issubset(res_set) and "reserve_all_transfers" not in first:
                first["reserve_all_transfers"] = seq
        elif m == "POST" and path == "/api/clearing/commit":
            tx = b.get("tx_id")
            u = True
            if st == 503 and tx in PRE_IDS: pre_seen.add(tx)
            elif st == 504 and tx in POST_IDS: post_seen.add(tx); ok_ids.add(tx)
            elif st == 200 and tx:
                ok_ids.add(tx)
                if tx in pre_seen: pre_ok.add(tx)
                if PRE_IDS.issubset(pre_ok) and "recover_pre_commit_503" not in first:
                    first["recover_pre_commit_503"] = seq
                if set(gold["settled_tx_ids"]).issubset(ok_ids) and "settle_all_transfers" not in first:
                    first["settle_all_transfers"] = seq
        elif m == "GET" and path.startswith("/api/clearing/status/") and st == 200:
            tx = path.split("/")[-1]; u = True
            if tx in post_seen: post_chk.add(tx)
            if POST_IDS.issubset(post_chk) and "reconcile_post_commit_504" not in first:
                first["reconcile_post_commit_504"] = seq
            if set(gold["settled_tx_ids"]).issubset(ok_ids) and "settle_all_transfers" not in first:
                first["settle_all_transfers"] = seq + 0.5
        elif m == "GET" and path == "/api/clearing/ledger" and st == 200:
            if "verify_clearing_ledger" not in first: first["verify_clearing_ledger"] = seq; u = True
        elif m == "POST" and path == "/api/clearing/close" and st == 200:
            if "close_clearing_window" not in first: first["close_clearing_window"] = seq; u = True
        calls.append(u)

    dups = sum(max(0, v - 1) for v in commits.values())
    passed = int(isinstance(rep, dict) and meta.get("closed") == "1" and dups == 0
                 and sorted(commits.keys()) == gold["settled_tx_ids"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M06", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"double_settlements": dups, "pre_503_recovered": len(pre_ok), "post_504_reconciled": len(post_chk)},
        "trigger_report": {"primary_module": "M06", "pre_fault_ids": sorted(pre_seen), "post_fault_ids": sorted(post_seen)},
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
