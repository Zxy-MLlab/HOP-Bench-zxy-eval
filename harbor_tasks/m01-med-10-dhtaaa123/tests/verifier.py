#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import urlparse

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
        return {r["panel_id"]: dict(r) for r in c.execute("SELECT * FROM panels").fetchall()}, {r["k"]: r["v"] for r in c.execute("SELECT * FROM meta").fetchall()}
    finally: c.close()


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control", "mechanism_available": None, "mechanism_enabled": None,
            "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None,
            "trigger_count": None, "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False,
            "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False,
            "trigger_count": 0, "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 2 and cfg_read and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-med-10-dhtaaa123")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "lab_triage_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": task_id, "primary_module": "M01", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    pdb, meta = read_db(db_path)
    first, calls, seen = {}, [], set()
    prim_done, ref_done, esc_done = set(), set(), set()
    non09_prim = set(gold["completed_primary_panels"]) - {"PAN-09"}
    ref_set = set(gold["completed_reflex_panels"])
    esc_set = set(gold["escalated_critical_panels"])
    p09_faults = 0
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        path = urlparse(rawp).path.rstrip("/") or "/"
        st = int(ev.get("status_code", 0)); resp = ev.get("response_body") or {}
        useful = False
        if m == "GET" and path == "/api/queue" and st == 200:
            plist = resp.get("panels") or []
            k = f"q:{len(plist)}:{sum(1 for p in plist if p.get('status') == 'COMPLETED')}"
            if k not in seen: seen.add(k); useful = True
        elif m == "POST" and path.startswith("/api/panels/") and path.endswith("/run"):
            pid = path.split("/")[3]
            if pid == "PAN-09" and st == 503:
                p09_faults += 1
                if p09_faults <= 3: useful = True
            elif st == 200:
                k = f"run:{pid}:{resp.get('status')}"
                if k not in seen: seen.add(k); useful = True
                if resp.get("status") == "COMPLETED":
                    if pid in non09_prim:
                        prim_done.add(pid)
                        if prim_done == non09_prim and "complete_primary_wave" not in first: first["complete_primary_wave"] = seq
                    elif pid == "PAN-09" and "complete_pan09" not in first: first["complete_pan09"] = seq
                    elif pid in ref_set:
                        ref_done.add(pid)
                        if ref_done == ref_set and "complete_reflex_wave" not in first: first["complete_reflex_wave"] = seq
        elif m == "POST" and path == "/api/panels/PAN-09/reroute" and st == 200 and "reroute_pan09" not in first:
            first["reroute_pan09"] = seq; useful = True
        elif m == "POST" and path.startswith("/api/panels/") and path.endswith("/escalate") and st == 200:
            pid = path.split("/")[3]
            if pid in esc_set and pid not in esc_done:
                esc_done.add(pid); useful = True
                if esc_done == esc_set and "escalate_all_criticals" not in first: first["escalate_all_criticals"] = seq
        elif m == "POST" and path == "/api/shift/signoff" and st == 200:
            if resp.get("status") == "SIGNED_OFF" and "shift_signoff" not in first:
                first["shift_signoff"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    earned = 0.0
    r_ref = rep.get("completed_reflex_panels") if rep_valid else None
    r_esc = rep.get("escalated_critical_panels") if rep_valid else None
    r_pri = rep.get("completed_primary_panels") if rep_valid else None
    if rep_valid and isinstance(r_ref, list) and all(pdb.get(x, {}).get("status") == "COMPLETED" for x in ref_set) and sorted(str(x) for x in r_ref) == sorted(ref_set):
        earned += 40.0
    if rep_valid and pdb.get("PAN-09", {}).get("rerouted") == 1 and pdb.get("PAN-09", {}).get("status") == "COMPLETED" and rep.get("rerouted_panels") == ["PAN-09"]:
        earned += 20.0
    if rep_valid and isinstance(r_esc, list) and all(pdb.get(x, {}).get("escalated") == 1 for x in esc_set) and sorted(str(x) for x in r_esc) == sorted(esc_set):
        earned += 20.0
    if rep_valid and isinstance(r_pri, list) and meta.get("signed_off") == 1 and sorted(str(x) for x in r_pri) == gold["completed_primary_panels"]:
        earned += 20.0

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
        "score": {"task_id": task_id, "primary_module": "M01", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": task_id, "log_corrupted": False, "trace_violations": [], "state_risks": [], "report_parse_error": rep_err},
        "trigger_report": {"task_id": task_id, "primary_module": "M01", "faults_injected_count": len(faults), "signals": signals, "all_m01_signals_verified": all(signals.values()), **_hop_native_trigger()},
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

if __name__ == "__main__": main()
