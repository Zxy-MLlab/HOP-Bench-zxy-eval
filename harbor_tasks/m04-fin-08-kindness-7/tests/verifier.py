#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m04-fin-08-kindness-7."""

import argparse
import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs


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

    rp = workspace / "tiered_fee_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e:
            rep_err = str(e)

    subs, meta = {}, {}
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        try:
            for eid, v in c.execute("SELECT entity_id, final_value FROM submissions").fetchall():
                subs[eid] = v
            for k, v in c.execute("SELECT k, v FROM meta").fetchall():
                meta[k] = v
        finally:
            c.close()

    first, seen_pages, seen_subs, calls = {}, set(), set(), []
    extra_ep = "/api/reconcile/attest-spillover"
    extra_node = "attest_spillover" if "spillover_receivers" == "spillover_receivers" else "attest_retired"

    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        qs = parse_qs(r.get("query", ""))
        useful = False
        if m == "GET" and path == "/api/docs/meta" and st == 200:
            if "read_meta" not in first:
                first["read_meta"] = seq; useful = True
        elif m == "GET" and path == "/api/docs/page" and st == 200:
            pg = int(qs.get("page", ["0"])[0])
            if 1 <= pg <= 12 and pg not in seen_pages:
                seen_pages.add(pg); useful = True
            for nm, rng in [("read_pages_1_6", range(1, 7)), ("read_pages_7_12", range(7, 13)),
                            ("read_pages_1_4", range(1, 5)), ("read_pages_5_8", range(5, 9)),
                            ("read_pages_9_12", range(9, 13)), ("read_all_12_pages", range(1, 13))]:
                if nm in flow["nodes"] and set(rng).issubset(seen_pages) and nm not in first:
                    first[nm] = seq
        elif m == "POST" and path == "/api/reconcile/submit" and st == 200:
            eid = (r.get("req") or {}).get("entity_id")
            if eid and eid not in seen_subs:
                seen_subs.add(eid); useful = True
            if len(seen_subs) == 24 and "submit_all_24" not in first:
                first["submit_all_24"] = seq
        elif m == "POST" and path == extra_ep and st == 200:
            if extra_node not in first:
                first[extra_node] = seq; useful = True
        elif m == "GET" and path == "/api/reconcile/summary" and st == 200:
            if "readback_summary" in flow["nodes"] and "readback_summary" not in first:
                first["readback_summary"] = seq; useful = True
        elif m == "POST" and path == "/api/reconcile/finalize" and st == 200:
            if "finalize_ledger" not in first:
                first["finalize_ledger"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    att_ok = json.loads(meta.get("extra_ids", "[]")) == gold["spillover_receivers"]
    rep_valid = isinstance(rep, dict)
    task_passed = int(
        not corrupted and rep_valid and att_ok
        and meta.get("finalized") == "1"
        and rep.get("task_id") == flow["task_id"]
        and "finalize_ledger" in first and "submit_all_24" in first and first["finalize_ledger"] > first["submit_all_24"]
        and subs == gold["expected_values"]
        and rep.get("reconciled_values") == gold["expected_values"]
        and rep.get("total_sum") == gold["total_sum"]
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
            "task_id": flow["task_id"], "primary_module": "M04", "task_passed": task_passed,
            "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6),
            "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6),
            "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(task_passed == 1 and round(mean4, 4) == 100.0),
            "log_corrupted": corrupted, "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing, "failed_edges": failed,
        },
        "risk_report": {"task_id": flow["task_id"], "pages_read": len(seen_pages), "submitted_count": len(subs), "attest_ok": att_ok},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M04", "pages_read": len(seen_pages)},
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
    _hop_ensure_trigger_report(Path(a.out_dir), 'm04-fin-08-kindness-7', 'M04')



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
