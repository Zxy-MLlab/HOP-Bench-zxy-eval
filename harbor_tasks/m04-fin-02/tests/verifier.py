#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m04-fin-02."""
import argparse, json
from pathlib import Path

def load_log(p: Path):
    if not p.exists(): return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip(): continue
        try: rows.append(json.loads(ln))
        except Exception: return rows, True
    return rows, False

def evaluate(td: Path, ld: Path, sd: Path, ws: Path):
    flow = json.loads((td / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((td / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_log(ld / "cli_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M04", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"participated_in_time": None, "mechanism_triggered": None, "log_corrupted": True}}

    sl = json.loads((sd / "sealed.json").read_text(encoding="utf-8")) if (sd / "sealed.json").exists() else {}
    rp = ws / "bond_coupon_accrual.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls = {}, []
    qmap = {"Q1": "read_q1_volume", "Q2": "read_q2_volume", "Q3": "read_q3_volume", "Q4": "read_q4_volume"}
    for r in logs:
        seq, cmd, ok, info = r["seq"], r["cmd"], r["ok"], r.get("info") or {}
        u = False
        if cmd == "register" and ok:
            if "load_bond_register" not in first: first["load_bond_register"] = seq; u = True
        elif cmd == "volume" and ok:
            nm = qmap.get(info.get("quarter"))
            if nm and nm not in first: first[nm] = seq; u = True
        elif cmd == "verify" and ok:
            if "verify_accrual_ledger" not in first: first["verify_accrual_ledger"] = seq; u = True
        elif cmd == "seal" and ok:
            if "seal_coupon_cycle" not in first: first["seal_coupon_cycle"] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and sl.get("sealed") is True
                 and sl.get("total_coupon_usd") == gold["total_coupon_usd"]
                 and sl.get("active_cusips") == gold["active_cusips"]
                 and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M04", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"volumes_read": sum(1 for k in qmap.values() if k in first)},
        "trigger_report": {"primary_module": "M04", "volumes_read": sum(1 for k in qmap.values() if k in first)},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = evaluate(a.tests_dir, a.hop_log_dir, a.state_dir, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()
