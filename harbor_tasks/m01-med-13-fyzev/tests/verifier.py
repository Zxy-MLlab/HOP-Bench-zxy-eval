#!/usr/bin/env python3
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

def evaluate(tests_dir: Path, log_dir: Path, state_dir: Path, ws: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_log(log_dir / "cli_audit.jsonl")
    if bad:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"]}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}

    st = json.loads((state_dir / "state.json").read_text(encoding="utf-8")) if (state_dir / "state.json").exists() else {}
    rp = ws / "clinical_signoff_closure.json"
    rep = None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception: rep = None

    first, calls = {}, []
    for r in logs:
        seq, cmd, ok, det = r["seq"], r["cmd"], r["ok"], r.get("detail") or {}
        u = False
        if cmd == "status" and ok:
            if "check_initial_status" not in first: first["check_initial_status"] = seq; u = True
        elif cmd == "advance-round" and ok:
            u = True
            if det.get("converged") and "run_signoff_rounds" not in first: first["run_signoff_rounds"] = seq
        elif cmd == "verify-convergence" and ok:
            if "verify_zero_pending" not in first: first["verify_zero_pending"] = seq; u = True
        elif cmd == "seal-docket" and ok:
            if "seal_git_docket" not in first: first["seal_git_docket"] = seq; u = True
        calls.append(u)

    passed = int(isinstance(rep, dict) and st.get("closed") is True and st.get("overshoot", 0) == 0 and rep == gold)
    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(m4, 6), "total": round(m4, 6), "reward": round(m4 / 100.0, 6), "log_corrupted": False, "missing_nodes": miss, "failed_edges": fail},
        "risk_report": {"overshoot": st.get("overshoot", 0), "steps": st.get("steps", 0)},
        "trigger_report": {"primary_module": "M01", "rounds_taken": st.get("round", 0)},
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
