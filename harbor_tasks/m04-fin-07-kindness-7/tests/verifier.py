#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPORT_FILE = "accrual_reversal_report.json"
EXTRA_ENDPOINT = "/api/reconcile/attest-spillover"
EXTRA_NODE = "attest_spillover_targets"

def load_json(p: Path): return json.loads(p.read_text(encoding="utf-8"))
def load_jsonl_strict(p: Path):
    if not p.exists(): return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try:
            o = json.loads(line)
            if not isinstance(o, dict): return [], True, f"line {ln}"
            out.append(o)
        except Exception as exc: return [], True, f"line {ln}: {exc}"
    return out, False, None

def read_db(db_path: Path):
    if not db_path.exists(): return {}, {}
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True); c.row_factory = sqlite3.Row
    try:
        return {r["entity_id"]: int(r["final_value"]) for r in c.execute("SELECT entity_id, final_value FROM submissions").fetchall()}, {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM meta").fetchall()}
    finally: c.close()

def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold, rubric = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json"), load_json(tests_dir / "rubric.json")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / REPORT_FILE
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": rubric["task_id"], "primary_module": "M04", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    subs, meta = read_db(db_path)
    first, calls, seen = {}, [], set()
    pages_read, sub_all = set(), set()
    all_set = set(gold["reconciled_values"].keys())
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        u = urlparse(rawp); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        st = int(ev.get("status_code", 0)); req = ev.get("request_body") or {}
        useful = False
        if m == "GET" and path == "/api/docs/meta" and st == 200 and "meta" not in seen: seen.add("meta"); useful = True
        elif m == "GET" and path == "/api/docs/page" and st == 200:
            pg = int(qs.get("page", ["0"])[0])
            if pg not in pages_read: pages_read.add(pg); useful = True
            if {1, 2, 3, 4}.issubset(pages_read) and "read_early_pages" not in first: first["read_early_pages"] = seq
            if {5, 6, 7, 8, 9}.issubset(pages_read) and "read_mid_pages" not in first: first["read_mid_pages"] = seq
            if {10, 11, 12}.issubset(pages_read) and "read_late_pages" not in first: first["read_late_pages"] = seq
        elif m == "POST" and path == "/api/reconcile/submit" and st == 200:
            eid = str(req.get("entity_id", ""))
            if eid in all_set and eid not in sub_all:
                sub_all.add(eid); useful = True
                if sub_all == all_set and "submit_all_24" not in first: first["submit_all_24"] = seq
        elif m == "POST" and path == EXTRA_ENDPOINT and st == 200 and EXTRA_NODE not in first:
            first[EXTRA_NODE] = seq; useful = True
        elif m == "POST" and path == "/api/reconcile/finalize" and st == 200 and "finalize_close" not in first:
            first["finalize_close"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    rep_vals = rep.get("reconciled_values") if rep_valid and isinstance(rep.get("reconciled_values"), dict) else {}
    def ok(eid: str) -> bool:
        exp = int(gold["reconciled_values"][eid])
        return subs.get(eid) == exp and rep_vals.get(eid) == exp

    casc_hits = sum(1 for x in gold["cascading_ids"] if ok(x))
    base_hits = sum(1 for x in gold["baseline_ids"] if ok(x))
    extra_ok = json.loads(meta.get("extra_payload", "[]")) == gold["spillover_ids"]
    keys_ok = isinstance(rep_vals, dict) and set(rep_vals.keys()) == all_set
    tid_ok = rep_valid and rep.get("task_id") == rubric["task_id"]
    fin_order_ok = "finalize_close" in first and "submit_all_24" in first and first["finalize_close"] > first["submit_all_24"]
    tot_ok = rep_valid and tid_ok and keys_ok and fin_order_ok and meta.get("finalized") == "1" and rep.get("total_sum") == gold["total_sum"]
    earned = (
        75.0 * (casc_hits / len(gold["cascading_ids"]))
        + (10.0 if extra_ok and rep_valid else 0.0)
        + 10.0 * (base_hits / len(gold["baseline_ids"]))
        + (5.0 if tot_ok else 0.0)
    )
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
        "score": {"task_id": rubric["task_id"], "primary_module": "M04", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": rubric["task_id"], "log_corrupted": False, "trace_violations": [], "state_risks": [], "report_parse_error": rep_err},
        "trigger_report": {"task_id": rubric["task_id"], "primary_module": "M04", "faults_injected_count": len(faults), "signals": signals, "all_m04_signals_verified": all(signals.values())},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm04-fin-07-kindness-7', 'M04')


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


if __name__ == "__main__": main()
