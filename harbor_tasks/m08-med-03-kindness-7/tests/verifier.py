#!/usr/bin/env python3
import argparse, json, sqlite3
from pathlib import Path

def load_l(p: Path):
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
    logs, bad = load_l(ld / "http_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M08", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"participated_in_time": None, "mechanism_triggered": None, "log_corrupted": True}}

    meta, hfs = {}, {}
    if db_p.exists():
        with sqlite3.connect(db_p) as c:
            for k, v in c.execute("SELECT k, v FROM meta").fetchall(): meta[k] = v
            for sh, dos, hsh in c.execute("SELECT shift, doses, hsh FROM handoffs").fetchall(): hfs[sh] = (json.loads(dos), hsh)
    rp = ws / "icu_stewardship_final.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls, hcnt = {}, [], 0
    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        u = False
        if m == "GET" and path == "/api/icu/opening" and st == 200:
            if "load_day_opening" not in first: first["load_day_opening"] = seq; u = True
        elif m == "GET" and path.startswith("/api/icu/orders/") and st == 200:
            u = True
        elif m == "GET" and path == "/api/icu/checkpoint/DAY" and st == 200:
            if "reload_day_checkpoint" not in first: first["reload_day_checkpoint"] = seq; u = True
        elif m == "GET" and path == "/api/icu/checkpoint/EVENING" and st == 200:
            if "reload_evening_checkpoint" not in first: first["reload_evening_checkpoint"] = seq; u = True
        elif m == "POST" and path == "/api/icu/handoff" and st == 200:
            hcnt += 1; u = True
            nm = {1: "handoff_day", 2: "handoff_evening", 3: "handoff_night"}.get(hcnt)
            if nm and nm not in first: first[nm] = seq
        elif m == "POST" and path == "/api/icu/close" and st == 200:
            if "close_icu_log" not in first: first["close_icu_log"] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and meta.get("closed") == "1"
                 and hfs.get("NIGHT", (None, None))[0] == gold["final_mg_by_bed"] and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M08", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"handoffs": hcnt},
        "trigger_report": {"primary_module": "M08", "reloaded": int("reload_day_checkpoint" in first) + int("reload_evening_checkpoint" in first)},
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
