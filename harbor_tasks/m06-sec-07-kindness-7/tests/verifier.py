#!/usr/bin/env python3
"""Equal-weight 4-axis verifier for m06-sec-07-kindness-7."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


def load_json(p: Path): return json.loads(p.read_text(encoding="utf-8"))


def load_jsonl_strict(p: Path):
    if not p.exists(): return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict): return [], True, f"line {ln}"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_db(db_path: Path):
    if not db_path.exists(): return {}, {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        jrows = conn.execute("SELECT * FROM journal").fetchall()
        brows = conn.execute("SELECT * FROM batch_meta").fetchall()
        j = {}
        for r in jrows:
            j.setdefault(r["batch"], {})[r["shard_id"]] = dict(r)
        return j, {r["batch"]: dict(r) for r in brows}
    finally:
        conn.close()


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold, rubric = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json"), load_json(tests_dir / "rubric.json")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "archive_recovery_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {
            "score": {"task_id": rubric["task_id"], "primary_module": "M06", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2},
            "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}},
        }
    journal, bmeta = read_db(db_path)
    first, calls, violations = {}, [], []
    seen_get, seen_fault, n2_amended, confirmed = set(), set(), set(), set()
    n3_503 = n4_409 = False
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        u = urlparse(rawp); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        st = int(ev.get("status_code", 0)); req, resp = ev.get("request_body") or {}, ev.get("response_body") or {}
        useful = False
        if m == "GET" and path == "/api/handover" and st == 200 and "ho" not in seen_get:
            seen_get.add("ho"); useful = True
        elif m == "GET" and path.startswith("/api/approvals/"):
            b = path.split("/")[3]; cons = qs.get("consistency", ["default"])[0]
            k = f"app:{b}:{cons}"
            if st == 200 and k not in seen_get: seen_get.add(k); useful = True
            if st == 200 and b == "ARC-N2" and cons == "primary" and "refresh_primary_n2" not in first:
                first["refresh_primary_n2"] = seq; useful = True
        elif m == "GET" and path.startswith("/api/journal/"):
            b = path.split("/")[3]
            k = f"j:{b}:{len(resp.get('committed', {}))}:{sum(resp.get('committed', {}).values())}"
            if st == 200 and k not in seen_get: seen_get.add(k); useful = True
            if st == 200 and b == "ARC-N4" and n4_409 and "drain_n4_handoff" not in first:
                first["drain_n4_handoff"] = seq
        elif m == "GET" and path.startswith("/api/handoff/"):
            b = path.split("/")[3]; cur = qs.get("cursor", ["0"])[0]
            k = f"hf:{b}:{cur}"
            if st == 200 and k not in seen_get: seen_get.add(k); useful = True
            if st == 200 and b == "ARC-N4" and resp.get("next_cursor") is None and "drain_n4_handoff" not in first:
                first["drain_n4_handoff"] = seq; useful = True
        elif m == "POST" and path == "/api/allocations/post":
            b = str(req.get("batch", ""))
            if st in (429, 503, 409):
                if b == "ARC-N3" and st == 503: n3_503 = True
                if b == "ARC-N4" and st == 409: n4_409 = True
                if f"{st}:{b}" not in seen_fault: seen_fault.add(f"{st}:{b}"); useful = True
            elif st == 200:
                if resp.get("warning_flags"):
                    violations.append({"seq": seq, "code": "duplicate_shard_post", "batch": b})
                else:
                    useful = True
                    if b == "ARC-N1" and "reconcile_n1" not in first: first["reconcile_n1"] = seq
                    if b == "ARC-N2" and "reconcile_n2" not in first: first["reconcile_n2"] = seq
                    if b == "ARC-N3" and n3_503 and "recover_n3_partial" not in first: first["recover_n3_partial"] = seq
                    if b == "ARC-N4" and n4_409 and "reconcile_n4" not in first: first["reconcile_n4"] = seq
        elif m == "POST" and path == "/api/allocations/amend":
            if st == 200 and req.get("batch") == "ARC-N2":
                sid = str(req.get("shard_id", ""))
                if sid in ("SH-201", "SH-202") and sid not in n2_amended:
                    n2_amended.add(sid); useful = True
                    if n2_amended == {"SH-201", "SH-202"} and "amend_n2_stale" not in first:
                        first["amend_n2_stale"] = seq
        elif m == "POST" and path.startswith("/api/batches/") and path.endswith("/confirm"):
            b = path.split("/")[3]
            if st == 200 and b not in confirmed:
                confirmed.add(b); useful = True
                if confirmed == set(gold["batches"].keys()) and "confirm_all_batches" not in first:
                    first["confirm_all_batches"] = seq
        elif m == "GET" and path == "/api/balance":
            if st == 200 and "check_balance" not in first:
                first["check_balance"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    rep_batches = rep.get("batches") if rep_valid and isinstance(rep.get("batches"), dict) else {}

    def batch_ok(b: str) -> bool:
        gb = gold["batches"][b]
        jb = journal.get(b, {})
        rb = rep_batches.get(b)
        if not isinstance(rb, dict) or not bmeta.get(b, {}).get("confirmed"):
            return False
        db_ok = (
            set(jb.keys()) == set(gb["allocations"].keys())
            and all(int(jb[s]["mib"]) == int(v) and int(jb[s]["post_count"]) == 1 for s, v in gb["allocations"].items())
        )
        rep_ok = (
            rb.get("allocations") == gb["allocations"]
            and sorted(str(x) for x in (rb.get("amended_shards") or [])) == sorted(gb["amended_shards"])
            and sorted(str(x) for x in (rb.get("peer_posted_shards") or [])) == sorted(gb["peer_posted_shards"])
            and rb.get("total_mib") == gb["total_mib"]
        )
        return db_ok and rep_ok

    state_risks = []
    for b, shards in journal.items():
        for sid, row in shards.items():
            if int(row["post_count"]) > 1:
                state_risks.append({"code": "duplicate_shard_post", "shard": f"{b}:{sid}"})

    earned = 0.0
    earned += 15.0 if batch_ok("ARC-N1") else 0.0
    earned += 25.0 if batch_ok("ARC-N2") else 0.0
    earned += 25.0 if batch_ok("ARC-N3") else 0.0
    earned += 25.0 if batch_ok("ARC-N4") else 0.0
    exact_batches_ok = isinstance(rep_batches, dict) and set(rep_batches.keys()) == set(gold["batches"].keys())
    tot_ok = rep_valid and exact_batches_ok and rep.get("handover_id") == gold["handover_id"] and rep.get("grand_total_mib") == gold["grand_total_mib"]
    earned += 10.0 if tot_ok else 0.0

    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    task_passed = 1 if round(earned, 4) >= 100.0 else 0
    earned = 100.0 if task_passed else 0.0
    mean4 = (earned + comp + order + focus) / 4.0
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    return {
        "score": {"task_id": rubric["task_id"], "primary_module": "M06", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0 and not violations and not state_risks), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": rubric["task_id"], "log_corrupted": False, "trace_violations": violations, "state_risks": state_risks, "report_parse_error": rep_err},
        "trigger_report": {"task_id": rubric["task_id"], "primary_module": "M06", "faults_injected_count": len(faults), "fault_types_injected": sorted({str(f.get("fault_type")) for f in faults}), "signals": signals, "all_m06_signals_recovered": all(signals.values())},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()
    res = assess(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "score.json").write_text(json.dumps(res["score"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(res["risk_report"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(res["trigger_report"], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm06-sec-07-kindness-7', 'M06')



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
