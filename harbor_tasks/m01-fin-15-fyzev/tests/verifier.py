#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m01-fin-15-fyzev."""

import argparse
import json
import sqlite3
from pathlib import Path


def load_jsonl(p: Path):
    if not p.exists():
        return [], False
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            return rows, True
    return rows, False


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_jsonl(hop_log_dir / "http_audit.jsonl")
    if corrupted:
        return {
            "score": {
                "task_id": flow["task_id"], "primary_module": flow["primary_module"], "task_passed": 0,
                "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0,
                "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0,
                "log_corrupted": True, "total_http_calls": 0, "useful_http_calls": 0,
                "missing_nodes": list(flow["nodes"]), "failed_edges": list(flow["edges"]),
            },
            "risk_report": {"task_id": flow["task_id"], "log_corrupted": True},
            "trigger_report": {"task_id": flow["task_id"], "primary_module": flow["primary_module"], "log_corrupted": True},
        }
    faults, _ = load_jsonl(hop_log_dir / "fault_events.jsonl")

    rp = workspace / "wire_allocation_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e:
            rep_err = str(e)

    kv, db_alloc, db_claw, db_def = {}, {}, [], []
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        try:
            for k, v in c.execute("SELECT k, v FROM kv").fetchall():
                kv[k] = v
            for aid, al, cl, df in c.execute("SELECT app_id, allocated, clawed_back, deferred FROM apps").fetchall():
                if al > 0: db_alloc[aid] = al
                if cl: db_claw.append(aid)
                if df: db_def.append(aid)
        finally:
            c.close()

    first, seen, calls = {}, set(), []
    stalled_id = "WIRE-06"
    stalled_polls = 0

    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        resp = r.get("resp") or {}
        useful = False
        if m == "GET" and path == "/api/register" and st == 200:
            useful = True
            if "read_register" not in first:
                first["read_register"] = seq
        elif m == "GET" and path.startswith("/api/items/") and path.endswith("/verify") and st == 200:
            aid = path.split("/")[3]
            if aid == stalled_id:
                stalled_polls += 1
                if stalled_polls <= 2:
                    useful = True
            elif f"v:{aid}" not in seen:
                seen.add(f"v:{aid}"); useful = True
                if "verify_round1" not in first:
                    first["verify_round1"] = seq
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/allocate") and st == 200:
            useful = True
            if "alloc_round1" not in first:
                first["alloc_round1"] = seq
        elif m == "POST" and path == f"/api/items/{stalled_id}/defer" and st == 200:
            if "defer_stalled" not in first:
                first["defer_stalled"] = seq; useful = True
        elif m == "POST" and path == "/api/round/advance" and st == 200:
            rnd = resp.get("round")
            conv = resp.get("converged")
            useful = True
            if rnd == 2 and "advance_to_r2" not in first:
                first["advance_to_r2"] = seq
            elif rnd == 3 and not conv and "advance_to_r3" not in first:
                first["advance_to_r3"] = seq
            elif conv and "confirm_converged" not in first:
                first["confirm_converged"] = seq
        elif m == "POST" and path == "/api/register/finalize" and st == 200:
            if "finalize_register" not in first:
                first["finalize_register"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    task_passed = int(
        not corrupted and rep_valid
        and kv.get("finalized") == "1"
        and kv.get("priority_violation", "0") == "0"
        and db_alloc == gold["allocated"]
        and sorted(db_claw) == gold["clawed_back"]
        and sorted(db_def) == gold["deferred"]
        and rep == gold
    )
    acc = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {
            "task_id": flow["task_id"], "primary_module": "M01", "task_passed": task_passed,
            "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6),
            "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6),
            "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(task_passed == 1 and round(mean4, 4) == 100.0),
            "log_corrupted": corrupted, "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing, "failed_edges": failed,
        },
        "risk_report": {"task_id": flow["task_id"], "stalled_polls": stalled_polls, "finalized": kv.get("finalized") == "1"},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "faults_injected_count": len(faults)},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
