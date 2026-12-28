#!/usr/bin/env python3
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

def evaluate(tests_dir: Path, log_dir: Path, state_dir: Path, ws: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_log(log_dir / "cli_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}

    meta, racks = {}, {}
    db = state_dir / "freezer.db"
    if db.exists():
        with sqlite3.connect(db) as c:
            for k, v in c.execute("SELECT k, v FROM meta").fetchall(): meta[k] = v
            for rid, al in c.execute("SELECT rack_id, allocated FROM racks").fetchall(): racks[rid] = al

    rp = ws / "freezer_convergence_report.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls = {}, []
    nmap = {"RACK-A": ("fill_rack_a", 40), "RACK-B": ("fill_rack_b", 30), "RACK-C": ("fill_rack_c", 50)}
    for r in logs:
        seq, act, ok, info = r["seq"], r["action"], r["ok"], r.get("info") or {}
        u = False
        if act == "inspect" and ok:
            if "inspect_racks" not in first: first["inspect_racks"] = seq; u = True
        elif act == "allocate" and ok:
            u = True
            rk = info.get("rack")
            if rk in nmap and info.get("new_allocated") == nmap[rk][1] and nmap[rk][0] not in first:
                first[nmap[rk][0]] = seq
        elif act == "lock" and ok:
            if "lock_freezer_db" not in first: first["lock_freezer_db"] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and meta.get("locked") == "1" and int(meta.get("overshoot", "0")) == 0
                 and racks == gold["final_allocations"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"overshoot": int(meta.get("overshoot", "0"))},
        "trigger_report": {"primary_module": "M01", "steps": int(meta.get("step", "0"))},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); res = evaluate(a.tests_dir, a.hop_log_dir, a.state_dir, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(res[k], indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
