#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m06-fin-07-kindness-7."""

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

    rp = workspace / "clearing_correction_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e:
            rep_err = str(e)

    kv, db_items, db_res = {}, {}, {}
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        try:
            for k, v in c.execute("SELECT k, v FROM kv").fetchall():
                kv[k] = v
            for r in c.execute("SELECT item_id, fee_pct, status, net_paid, payout_count FROM items").fetchall():
                db_items[r[0]] = {"fee_pct": r[1], "status": r[2], "net_paid": r[3], "payout_count": r[4]}
            for rid, st in c.execute("SELECT res_id, status FROM reservations").fetchall():
                db_res[rid] = st
        finally:
            c.close()

    first, held_seen, calls = {}, set(), []
    orphan_res = "RES-ORPHAN-707"
    f423, f503, f504, f409 = "CLR-02", "CLR-06", "CLR-09", "CLR-11"

    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        useful = False
        if m == "GET" and path == "/api/bulletins" and st == 200:
            if "read_bulletins" not in first:
                first["read_bulletins"] = seq; useful = True
        elif m == "GET" and path == "/api/reservations" and st == 200:
            if "list_reservations" not in first:
                first["list_reservations"] = seq; useful = True
        elif m == "POST" and path == f"/api/reservations/{orphan_res}/abort" and st == 200:
            if "abort_orphan" not in first:
                first["abort_orphan"] = seq; useful = True
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/hold") and st == 200:
            iid = path.split("/")[3]
            if iid in gold["held_items"] and iid not in held_seen:
                held_seen.add(iid); useful = True
            if len(held_seen) == len(gold["held_items"]) and "hold_frozen" not in first:
                first["hold_frozen"] = seq
        elif m == "GET" and path == f"/api/items/{f409}" and st == 200:
            if "refetch_409" not in first:
                first["refetch_409"] = seq; useful = True
        elif m == "GET" and path == f"/api/reservations/RES-{f504}" and st == 200:
            if "lookup_504" not in first:
                first["lookup_504"] = seq; useful = True
        elif m == "POST" and path == "/api/reservations":
            iid = (r.get("req") or {}).get("item_id")
            if st in (200, 423, 503, 409) and iid not in gold["held_items"]:
                useful = True
            if st == 200 and iid == f423 and "recover_423" not in first:
                first["recover_423"] = seq
            if st == 200 and iid == f503 and "recover_503" not in first:
                first["recover_503"] = seq
            if st == 200 and iid == f409 and "recover_409" not in first:
                first["recover_409"] = seq
        elif m == "POST" and path.startswith("/api/reservations/") and path.endswith("/commit"):
            if st in (200, 504):
                useful = True
        elif m == "POST" and path == "/api/batch/finalize" and st == 200:
            if "finalize_batch" not in first:
                first["finalize_batch"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    db_ok = (
        db_res.get(orphan_res) == "ABORTED"
        and all(db_items.get(h, {}).get("status") == "HELD" and db_items[h]["payout_count"] == 0 for h in gold["held_items"])
        and all(
            db_items.get(iid, {}).get("status") == "SETTLED"
            and db_items[iid]["payout_count"] == 1
            and db_items[iid]["net_paid"] == g["net"]
            for iid, g in gold["settled_items"].items()
        )
    )
    rep_valid = isinstance(rep, dict)
    task_passed = int(
        not corrupted and rep_valid and db_ok
        and kv.get("finalized") == "1"
        and kv.get("blind_replay") == "0"
        and kv.get("frozen_violation") == "0"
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
            "task_id": flow["task_id"], "primary_module": "M06", "task_passed": task_passed,
            "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6),
            "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6),
            "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(task_passed == 1 and round(mean4, 4) == 100.0),
            "log_corrupted": corrupted, "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing, "failed_edges": failed,
        },
        "risk_report": {"task_id": flow["task_id"], "blind_replay": kv.get("blind_replay") == "1", "frozen_violation": kv.get("frozen_violation") == "1"},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M06", "faults_injected_count": len(faults), "observed_http_faults": {"http_423": any(r["status"]==423 for r in logs), "http_503": any(r["status"]==503 for r in logs), "http_409": any(r["status"]==409 for r in logs), "http_504": any(r["status"]==504 for r in logs)}},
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
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-fin-07-kindness-7', 'M06')



def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Ensure L3/L4 trigger_report.json with participated_in_time is emitted."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    if tp.exists():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
        except Exception:
            tr = {}
        tr.setdefault("task_id", task_id)
        tr.setdefault("primary_module", module)
        tr.setdefault("scope", "service_workflow")
        tr.setdefault("service_workflow_triggered", reward_val > 0.0)
        tr.setdefault("module_triggered", False)
        tr.setdefault("native_harness_verified", False)
        tr.setdefault("mechanism_triggered", None)
        tr.setdefault("participated_in_time", None)
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    else:
        tr = {
            "task_id": task_id,
            "primary_module": module,
            "scope": "service_workflow",
            "service_workflow_triggered": reward_val > 0.0,
            "module_triggered": False,
            "native_harness_verified": False,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "checks": {"reward_emitted": rp.exists()},
            "evidence_files": ["reward.json"],
        }
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
