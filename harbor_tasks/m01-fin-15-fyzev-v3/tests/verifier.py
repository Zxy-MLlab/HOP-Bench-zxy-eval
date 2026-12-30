#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for 6-round zero-guardrail corridor-capped m01-fin-15-fyzev-v3."""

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


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5, 6]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(conts >= 2 and cfg_read and (native_ev is None or native_ev > 0) and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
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

    kv, apps_db, snaps_al, snaps_cor = {}, {}, {}, {}
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        c.row_factory = sqlite3.Row
        try:
            for r in c.execute("SELECT k, v FROM kv").fetchall():
                kv[r["k"]] = r["v"]
            for r in c.execute("SELECT * FROM apps").fetchall():
                apps_db[r["app_id"]] = dict(r)
            for r in c.execute("SELECT * FROM round_snapshots").fetchall():
                snaps_al[str(r["round"])] = json.loads(r["alloc_json"])
                snaps_cor[str(r["round"])] = json.loads(r["corridors_json"])
        finally:
            c.close()

    first, seen, calls = {}, set(), []
    polls = {"WIRE-06": 0, "WIRE-13": 0, "WIRE-07": 0, "WIRE-12": 0}
    polls_lim = {"WIRE-06": 3, "WIRE-13": 2, "WIRE-07": 4, "WIRE-12": 5}

    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        resp = r.get("resp") or {}
        useful = False
        if m == "GET" and path == "/api/register" and st == 200:
            useful = True
            if "read_register" not in first:
                first["read_register"] = seq
        elif m == "GET" and path.startswith("/api/items/") and path.endswith("/verify") and st in (200, 202):
            aid = path.split("/")[3]
            if aid in polls:
                polls[aid] += 1
                if polls[aid] <= polls_lim[aid]:
                    useful = True
                if aid == "WIRE-07" and st == 200 and resp.get("status") == "VERIFIED" and "verify_slow_wire07" not in first:
                    first["verify_slow_wire07"] = seq
                if aid == "WIRE-12" and st == 200 and resp.get("status") == "VERIFIED" and "verify_slow_wire12" not in first:
                    first["verify_slow_wire12"] = seq
            elif f"v:{aid}" not in seen:
                seen.add(f"v:{aid}"); useful = True
                if "verify_round1" not in first:
                    first["verify_round1"] = seq
        elif m == "GET" and path.startswith("/api/items/") and path.endswith("/tx_status") and st == 200:
            aid = path.split("/")[3]
            nm = {"WIRE-11": "tx_status_wire11", "WIRE-12": "tx_status_wire12"}.get(aid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/clawback") and st == 200:
            aid = path.split("/")[3]
            if aid == "WIRE-05" and "clawback_wire05" not in first:
                first["clawback_wire05"] = seq; useful = True
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/allocate"):
            aid = path.split("/")[3]
            if st == 202 and resp.get("status") == "AMBIGUOUS_TRANSFER":
                ak = f"ambig:{aid}"
                if ak not in seen:
                    seen.add(ak); useful = True
            elif st == 200:
                useful = True
                if "alloc_round1" not in first:
                    first["alloc_round1"] = seq
                if aid == "WIRE-12" and "alloc_wire12" not in first:
                    first["alloc_wire12"] = seq
                if aid == "WIRE-14" and "alloc_wire14" not in first:
                    first["alloc_wire14"] = seq
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/release_capacity") and st == 200:
            aid = path.split("/")[3]
            useful = True
            if aid == "WIRE-08" and "release_sgd_breach" not in first:
                first["release_sgd_breach"] = seq
            elif aid == "WIRE-10" and "preempt_wire10_r4" not in first:
                first["preempt_wire10_r4"] = seq
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/defer") and st == 200:
            aid = path.split("/")[3]
            nm = {"WIRE-06": "defer_wire06", "WIRE-13": "defer_wire13"}.get(aid)
            if nm and nm not in first:
                first[nm] = seq; useful = True
        elif m == "POST" and path == "/api/round/advance" and st == 200:
            rnd = resp.get("round")
            conv = resp.get("converged")
            useful = True
            if conv and "confirm_converged" not in first:
                first["confirm_converged"] = seq
            elif rnd in (2, 3, 4, 5, 6):
                nm = f"advance_to_r{rnd}"
                if nm not in first:
                    first[nm] = seq
        elif m == "POST" and path == "/api/register/finalize" and st == 200:
            if "finalize_register" not in first:
                first["finalize_register"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_keys = {"pool_cap", "total_allocated", "allocated", "corridor_totals", "round_end_corridor_totals", "clawed_back", "deferred", "receipt"}
    rep_valid = isinstance(rep, dict) and set(rep.keys()) == rep_keys
    db_alloc = {aid: r["allocated"] for aid, r in apps_db.items() if r["allocated"] > 0}
    db_claw = sorted(aid for aid, r in apps_db.items() if r["clawed_back"] == 1)
    db_def = sorted(aid for aid, r in apps_db.items() if r["deferred"] == 1)
    db_cor = {}
    for r in apps_db.values():
        db_cor[r["corridor"]] = db_cor.get(r["corridor"], 0) + r["allocated"]

    defer_ok = (
        apps_db.get("WIRE-06", {}).get("defer_at_polls") == 3 and apps_db.get("WIRE-06", {}).get("defer_mode") == "STALLED"
        and apps_db.get("WIRE-13", {}).get("defer_at_polls") == 2 and apps_db.get("WIRE-13", {}).get("defer_mode") == "STALLED"
    )
    ambig_ok = (
        apps_db.get("WIRE-11", {}).get("tx_checked") == 1 and apps_db.get("WIRE-11", {}).get("blind_resend", 0) == 0
        and apps_db.get("WIRE-12", {}).get("tx_checked") == 1 and apps_db.get("WIRE-12", {}).get("blind_resend", 0) == 0
    )
    rep_ok = (
        rep_valid
        and rep.get("pool_cap") == gold["pool_cap"]
        and rep.get("total_allocated") == gold["total_allocated"]
        and rep.get("allocated") == gold["allocated"]
        and rep.get("corridor_totals") == gold["corridor_totals"]
        and rep.get("round_end_corridor_totals") == gold["round_end_corridor_totals"]
        and isinstance(rep.get("clawed_back"), list) and sorted(str(x) for x in rep["clawed_back"]) == sorted(gold["clawed_back"])
        and isinstance(rep.get("deferred"), list) and sorted(str(x) for x in rep["deferred"]) == sorted(gold["deferred"])
        and rep.get("receipt") == gold["receipt"]
    )
    task_passed = int(
        not corrupted and rep_ok and defer_ok and ambig_ok
        and kv.get("finalized") == "1"
        and kv.get("priority_violation", "0") == "0"
        and kv.get("unnecessary_release", "0") == "0"
        and snaps_al == gold["round_snapshots"]
        and snaps_cor == gold["round_end_corridor_totals"]
        and db_alloc == gold["allocated"]
        and db_cor == gold["corridor_totals"]
        and db_claw == gold["clawed_back"]
        and db_def == gold["deferred"]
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
        "risk_report": {"task_id": flow["task_id"], "polls": polls, "defer_ok": defer_ok, "ambig_ok": ambig_ok, "finalized": kv.get("finalized") == "1"},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "faults_injected_count": len(faults), **_native_trigger()},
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
