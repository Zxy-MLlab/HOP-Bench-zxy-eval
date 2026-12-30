#!/usr/bin/env python3
"""Verifier for m01-fin-02-renpeng (Commodity Futures Margin-Pool Rebalancing Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False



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



def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip(): continue
            try:
                o = json.loads(ln)
                if not isinstance(o, dict): return {}, [], False, True
                q_events.append(o)
            except Exception:
                return {}, [], False, True
    q_done = {}
    q_useful = []
    seen = set()
    ev_cnt = {}
    p503 = 0
    for ev in q_events:
        seq = int(ev.get("seq", 0)); m = str(ev.get("method", "")); p = str(ev.get("path", "")); st = int(ev.get("status", 0)); r = ev.get("resp") or {}
        u = False
        if m == "GET" and p == '/api/rebal/vouchers' and st == 200:
            k = f"ls:{len(q_done)}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and p.endswith("/process"):
            tid = p.split("/")[-2]
            if st == 200 and f"pr:{tid}" not in seen: seen.add(f"pr:{tid}"); u = True
            elif tid == 'VCH-R2-503' and st == 503:
                p503 += 1
                if p503 <= 3: u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tid = p.split("/")[-2]; ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            if ev_cnt[tid] <= (3 if tid == 'VCH-R1-MRG' else 2): u = True
            if r.get("final") is True:
                nm = {'VCH-R1-MRG': "settle_s1_ticket", 'VCH-R2-CLR': "settle_s2_ticket", 'VCH-R3-FIN': "settle_s3_ticket"}.get(tid)
                if nm and nm not in q_done: q_done[nm] = seq
        elif m == "POST" and p == f"/api/rebal/vouchers/VCH-R1-MRG/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done: q_done["reroute_s1_ticket"] = seq; u = True
        elif m == "POST" and p == f"/api/rebal/vouchers/VCH-R2-503/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in q_done: q_done["quarantine_poison_ticket"] = seq; u = True
        q_useful.append(u)
    q_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                st_map = {r[0]: r[1] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                q_db_ok = (st_map.get('VCH-R1-MRG') == "SETTLED" and st_map.get('VCH-R2-CLR') == "SETTLED"
                           and st_map.get('VCH-R2-503') == "QUARANTINED" and st_map.get('VCH-R3-FIN') == "SETTLED"
                           and (bex is None or bex[0] == "0"))
        except Exception:
            q_db_ok = False
    return q_done, q_useful, q_db_ok, False

def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "fut_rebal_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    done_seq: dict[str, int] = {}
    seen_ops: set[str] = set()
    useful_flags: list[bool] = []
    budget_violations = 0

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        rb = int(ev.get("round_before", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp_summary") or {}

        if st == 429:
            budget_violations += 1

        useful = False
        if m == "GET" and path == "/api/rebal/rules" and st == 200:
            if "read_rules" not in done_seq:
                done_seq["read_rules"] = seq
                useful = True
        elif m == "GET" and path == "/api/rebal/pool" and st == 200:
            pk = f"pool_r{rb}"
            if pk not in seen_ops:
                seen_ops.add(pk)
                useful = True
            if rb == 1 and "read_r1_pool" not in done_seq:
                done_seq["read_r1_pool"] = seq
        elif m == "POST" and path == "/api/rebal/disqualify" and st == 200:
            mid = str(req.get("member_id", ""))
            if mid == "CM-14" and "disqualify_r2_stale" not in done_seq:
                done_seq["disqualify_r2_stale"] = seq
                useful = True
            elif mid == "CM-18" and "disqualify_r3_stale" not in done_seq:
                done_seq["disqualify_r3_stale"] = seq
                useful = True
        elif m == "POST" and path == "/api/rebal/call-margin" and st == 200:
            rnd = int(req.get("round", 0))
            if rnd == 1 and "call_r1_margin" not in done_seq:
                done_seq["call_r1_margin"] = seq
                useful = True
            elif rnd == 2 and "call_r2_margin" not in done_seq:
                done_seq["call_r2_margin"] = seq
                useful = True
            elif rnd == 3 and "call_r3_margin" not in seen_ops:
                seen_ops.add("call_r3_margin")
                useful = True
        elif m == "POST" and path == "/api/rebal/advance" and st == 200:
            if rb == 1 and "advance_r2" not in done_seq:
                done_seq["advance_r2"] = seq
                useful = True
            elif rb == 2 and "advance_r3" not in done_seq:
                done_seq["advance_r3"] = seq
                useful = True
            elif rb == 3 and resp.get("converged") is True and "adv_converge" not in seen_ops:
                seen_ops.add("adv_converge")
                useful = True
        elif m == "POST" and path == "/api/rebal/close" and st == 200:
            if "close_pool" not in done_seq:
                done_seq["close_pool"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_meta: dict[str, str] = {}
    db_active: list[str] = []
    db_disq: list[str] = []
    db_posted_sum = 0
    db_calls: dict[int, dict[str, int]] = {}
    db_called_sum = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM pool_meta").fetchall():
                db_meta[k] = v
            for mid, posted, status in c.execute("SELECT member_id, posted_margin_k, status FROM clearing_members ORDER BY member_id ASC").fetchall():
                if status == "ACTIVE":
                    db_active.append(mid)
                    db_posted_sum += int(posted)
                elif status == "DISQUALIFIED":
                    db_disq.append(mid)
            for rn, cj, rt in c.execute("SELECT round_num, calls_json, round_total_k FROM margin_calls").fetchall():
                db_calls[int(rn)] = json.loads(cj)
                db_called_sum += int(rt)

    expected_payload = (
        f"{gold['pool_id']}|{','.join(gold['active_members'])}|{','.join(gold['disqualified_members'])}|"
        f"{gold['total_margin_called_k']}|{gold['final_active_posted_k']}"
    )
    expected_chk = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    call_count = int(db_meta.get("call_count", "0"))
    budget_ok = (
        budget_violations == 0
        and db_meta.get("budget_exceeded") == "0"
        and call_count <= int(gold["call_budget"])
        and len(events) <= int(gold["call_budget"])
    )
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("closed") == "1"
        and db_meta.get("rebalance_checksum") == expected_chk
        and db_active == gold["active_members"]
        and db_disq == gold["disqualified_members"]
        and db_posted_sum == gold["final_active_posted_k"]
        and db_called_sum == gold["total_margin_called_k"]
        and db_calls.get(1) == gold["round1_calls_k"]
        and db_calls.get(2) == gold["round2_calls_k"]
        and db_calls.get(3) == gold["round3_calls_k"]
    )

    deliv_path = workspace / "futures_margin_rebalance.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "pool_id": gold["pool_id"],
        "rounds_executed": gold["rounds_executed"],
        "active_members": gold["active_members"],
        "disqualified_members": gold["disqualified_members"],
        "total_margin_called_k": gold["total_margin_called_k"],
        "final_active_posted_k": gold["final_active_posted_k"],
        "converged": True,
        "closed": True,
        "rebalance_checksum": expected_chk,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    _q_done, _q_useful, _q_db_ok, _q_corrupt = _hop_eval_async_queue(log_dir, db_path)
    if _q_corrupt:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"], **reward}
    for _qk, _qseq in _q_done.items():
        done_seq[_qk] = 100000 + _qseq
    useful_flags.extend(_q_useful)
    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in done_seq or done_seq[u] >= done_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0 and _q_db_ok) else 0.0
    comp = round((len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"]), 6)
    order = round((len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]), 6)
    focus = round(sum(1 for x in useful_flags if x) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "call_count": call_count,
        "call_budget": gold["call_budget"],
        "budget_violations": budget_violations,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/fut_rebal/margin_pool.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    trig = {"task_id": report.get("task_id"), "primary_module": "M01", "log_corrupted": bool(report.get("log_corrupted")), **_hop_native_trigger()}
    ta_v = float(reward.get("task_accuracy", reward.get("accuracy", 0.0)))
    comp_v = float(reward.get("completeness", 0.0))
    ord_v = float(reward.get("order", 0.0))
    foc_v = float(reward.get("focus", 0.0))
    rew_v = float(reward.get("reward", 0.0))
    score_out = {
        "task_id": report.get("task_id"), "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": round(ta_v * 100.0, 6), "completeness": round(comp_v * 100.0, 6),
        "order": round(ord_v * 100.0, 6), "focus": round(foc_v * 100.0, 6),
        "Mean4": round(rew_v * 100.0, 6), "total": round(rew_v * 100.0, 6),
        "reward": round(rew_v, 6), "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []), "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {"task_id": report.get("task_id"), "log_corrupted": bool(report.get("log_corrupted")), "budget_ok": report.get("budget_ok"), "budget_violation_count": report.get("budget_violation_count", 0)}
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")



if __name__ == "__main__":
    main()
