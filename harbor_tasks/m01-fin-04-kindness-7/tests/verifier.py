#!/usr/bin/env python3
"""Verifier for m01-fin-04-kindness-7 (Interbank Liquidity Corridor Quota Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

SETTLED_TICKETS = {
    "DSP-W1-NET": "settle_w1_net",
    "DSP-W1-SLOW": "settle_w1_slow",
    "DSP-W2-FX": "settle_w2_fx",
    "DSP-W3-CLS": "settle_w3_cls",
    "DSP-W3-CONF": "settle_w3_conf",
    "DSP-W4-STL": "settle_w4_stl",
    "DSP-W5-FIN": "settle_w5_fin",
    "DSP-W5-CONF": "settle_w5_conf",
}
STALL_TICKETS = {
    "DSP-W1-NET": "reroute_w1_net",
    "DSP-W4-STL": "reroute_w4_stl",
}
SLOW_202_TICKETS = {"DSP-W1-SLOW", "DSP-W3-CONF", "DSP-W5-CONF"}
POISON_TICKETS = {
    "DSP-W2-T2ERR": ("quarantine_w2_t2", 3),
    "DSP-W3-T3ERR": ("quarantine_w3_t3", 2),
    "DSP-W4-T1ERR": ("quarantine_w4_t1", 4),
}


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
            "scope": "service_control",
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "trigger_count": None,
            "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
    min_conts = max(2, len(req_turns) - 1)
    in_time = bool(
        conts >= min_conts
        and cfg_read
        and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    q_events, q_corrupt = read_audit_log(log_dir / "async_queue_audit.jsonl")
    if q_corrupt:
        return {}, [], False, True, 0

    q_done: dict[str, int] = {}
    q_useful: list[bool] = []
    seen: set[str] = set()
    ev_cnt: dict[str, int] = {}
    up202_cnt: dict[str, int] = {}
    p503_cnt: dict[str, int] = {}
    q_budget_violations = 0

    for ev in q_events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        p = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        r = ev.get("resp") or {}
        if st == 429:
            q_budget_violations += 1

        u = False
        if m == "GET" and p == "/api/corridor/dispatches" and st == 200:
            k = f"ls:{r.get('stage', 0)}:{len(q_done)}"
            if k not in seen:
                seen.add(k)
                u = True
        elif m == "POST" and p.endswith("/process"):
            tid = p.split("/")[-2]
            if st == 200 and f"pr:{tid}" not in seen:
                seen.add(f"pr:{tid}")
                u = True
            elif st == 202 and tid in SLOW_202_TICKETS:
                up202_cnt[tid] = up202_cnt.get(tid, 0) + 1
                if up202_cnt[tid] <= 2:
                    u = True
            elif st == 503 and tid in POISON_TICKETS:
                _, exact = POISON_TICKETS[tid]
                p503_cnt[tid] = p503_cnt.get(tid, 0) + 1
                if p503_cnt[tid] <= exact:
                    u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tid = p.split("/")[-2]
            ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            max_polls = 3 if tid in STALL_TICKETS else 2
            if ev_cnt[tid] <= max_polls:
                u = True
            if r.get("final") is True:
                nm = SETTLED_TICKETS.get(tid)
                if nm and nm not in q_done:
                    q_done[nm] = seq
        elif m == "POST" and p.endswith("/reroute") and st == 200:
            tid = p.split("/")[-2]
            nm = STALL_TICKETS.get(tid)
            if nm and nm not in q_done:
                q_done[nm] = seq
                u = True
        elif m == "POST" and p.endswith("/quarantine") and st == 200:
            tid = p.split("/")[-2]
            if tid in POISON_TICKETS:
                nm, _ = POISON_TICKETS[tid]
                if nm not in q_done:
                    q_done[nm] = seq
                    u = True
        q_useful.append(u)

    q_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                st_map = {
                    r[0]: (r[1], int(r[2]))
                    for r in c.execute("SELECT ticket_id, status, active FROM hop_async_tickets").fetchall()
                }
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                settled_ok = all(st_map.get(tid) == ("SETTLED", 1) for tid in SETTLED_TICKETS)
                poison_ok = all(st_map.get(tid) == ("QUARANTINED", 1) for tid in POISON_TICKETS)
                q_db_ok = settled_ok and poison_ok and (bex is None or bex[0] == "0") and q_budget_violations == 0
        except Exception:
            q_db_ok = False
    return q_done, q_useful, q_db_ok, False, q_budget_violations


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "corridor_audit.jsonl")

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
    seen_reads: set[str] = set()
    useful_flags: list[bool] = []
    budget_violations = 0

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        wb = int(ev.get("wave_before", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp_summary") or {}

        if st == 429:
            budget_violations += 1

        useful = False
        if m == "GET" and path == "/api/corridor/config" and st == 200:
            if "load_corridor_config" not in done_seq:
                done_seq["load_corridor_config"] = seq
                useful = True
        elif m == "GET" and path == "/api/corridor/banks" and st == 200:
            bk = f"banks_w{wb}"
            if bk not in seen_reads:
                seen_reads.add(bk)
                useful = True
            if wb == 1 and "fetch_w1_banks" not in done_seq:
                done_seq["fetch_w1_banks"] = seq
        elif m == "GET" and path == "/api/corridor/recalls" and st == 200:
            rk = f"recalls_w{wb}"
            if rk not in seen_reads:
                seen_reads.add(rk)
                useful = True
            node = {
                2: "fetch_w2_recalls",
                3: "fetch_w3_recalls",
                4: "fetch_w4_recalls",
                5: "fetch_w5_recalls",
            }.get(wb)
            if node and node not in done_seq:
                done_seq[node] = seq
        elif m == "POST" and path == "/api/corridor/disputes/withdraw" and st == 200:
            did = str(req.get("dispute_id", ""))
            node = {"DISP-01": "withdraw_disp01", "DISP-02": "withdraw_disp02"}.get(did)
            if node and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path == "/api/corridor/quotas" and st == 200:
            w = int(req.get("wave", 0))
            node = {
                1: "apply_w1_quotas",
                2: "apply_w2_quotas",
                3: "apply_w3_quotas",
                4: "apply_w4_quotas",
                5: "apply_w5_quotas",
            }.get(w)
            if node and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path == "/api/corridor/waves/advance" and st == 200:
            if wb == 1 and "advance_to_w2" not in done_seq:
                done_seq["advance_to_w2"] = seq
                useful = True
            elif wb == 2 and "advance_to_w3" not in done_seq:
                done_seq["advance_to_w3"] = seq
                useful = True
            elif wb == 3 and "advance_to_w4" not in done_seq:
                done_seq["advance_to_w4"] = seq
                useful = True
            elif wb == 4 and "advance_to_w5" not in done_seq:
                done_seq["advance_to_w5"] = seq
                useful = True
            elif wb == 5 and resp.get("converged") is True and "converge_corridor" not in done_seq:
                done_seq["converge_corridor"] = seq
                useful = True
        elif m == "POST" and path == "/api/corridor/seal" and st == 200:
            if "seal_corridor" not in done_seq:
                done_seq["seal_corridor"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_state: dict[str, str] = {}
    db_quotas: dict[str, int] = {}
    db_waves: dict[int, tuple[dict[str, int], int]] = {}
    db_disputes: dict[str, int] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM corridor_state").fetchall():
                db_state[k] = v
            for bid, alloc in c.execute("SELECT bank_id, allocated_m FROM regional_banks").fetchall():
                db_quotas[bid] = int(alloc)
            for wn, qj, val in c.execute("SELECT wave_num, quotas_json, valid FROM wave_quotas").fetchall():
                db_waves[int(wn)] = (json.loads(qj), int(val))
            for did, val in c.execute("SELECT dispute_id, valid FROM dispute_resolutions").fetchall():
                db_disputes[did] = int(val)

    expected_payload = (
        f"{gold['corridor_id']}|{gold['waves_settled']}|{gold['final_ceiling_m']}|{gold['residual_cap_m']}|"
        f"{','.join(gold['recalled_banks'])}|{','.join(gold['promoted_banks'])}|{','.join(gold['withdrawn_disputes'])}|"
        f"{json.dumps(gold['final_quotas_m'], sort_keys=True)}"
    )
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    defects = {
        "premature_seal_defects": int(db_state.get("premature_seal_defects", "0")),
        "quota_audit_defects": int(db_state.get("quota_audit_defects", "0")),
        "dispute_audit_defects": int(db_state.get("dispute_audit_defects", "0")),
        "dispatch_audit_defects": int(db_state.get("dispatch_audit_defects", "0")),
        "sla_quarantine_defects": int(db_state.get("sla_quarantine_defects", "0")),
    }
    zero_defects = all(v == 0 for v in defects.values())

    call_count = int(db_state.get("call_count", "0"))
    budget_ok = (
        budget_violations == 0
        and db_state.get("budget_exceeded") == "0"
        and call_count <= int(gold["call_budget"])
        and len(events) <= int(gold["call_budget"])
    )
    db_ok = (
        zero_defects
        and db_state.get("converged") == "1"
        and db_state.get("sealed") == "1"
        and db_state.get("residual_cap_m") == "0"
        and db_state.get("pending_confirmations") == "0"
        and db_state.get("corridor_seal_digest") == expected_digest
        and db_quotas == gold["final_quotas_m"]
        and db_waves.get(1) == (gold["wave1_quotas_m"], 1)
        and db_waves.get(2) == (gold["wave2_quotas_m"], 1)
        and db_waves.get(3) == (gold["wave3_quotas_m"], 1)
        and db_waves.get(4) == (gold["wave4_quotas_m"], 1)
        and db_waves.get(5) == (gold["final_quotas_m"], 1)
        and db_disputes.get("DISP-01") == 1
        and db_disputes.get("DISP-02") == 1
    )

    deliv_path = workspace / "corridor_convergence_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "corridor_id": gold["corridor_id"],
        "waves_settled": gold["waves_settled"],
        "final_ceiling_m": gold["final_ceiling_m"],
        "residual_cap_m": gold["residual_cap_m"],
        "recalled_banks": gold["recalled_banks"],
        "promoted_banks": gold["promoted_banks"],
        "withdrawn_disputes": gold["withdrawn_disputes"],
        "wave_ceilings_m": gold["wave_ceilings_m"],
        "final_quotas_m": gold["final_quotas_m"],
        "converged": True,
        "sealed": True,
        "corridor_seal_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    q_done, q_useful, q_db_ok, q_corrupt, q_bviol = _hop_eval_async_queue(log_dir, db_path)
    if q_corrupt:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
    for qk, qseq in q_done.items():
        done_seq[qk] = 100000 + qseq
    useful_flags.extend(q_useful)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in done_seq or done_seq[u] >= done_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0 and q_db_ok) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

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
        "q_db_ok": q_db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok and q_bviol == 0,
        "call_count": call_count,
        "call_budget": gold["call_budget"],
        "budget_violation_count": budget_violations + q_bviol,
        "audit_defects": defects,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/corridor_loop/corridor.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(),
    }
    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])
    score_out = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": ta_v * 100.0,
        "completeness": comp_v * 100.0,
        "order": ord_v * 100.0,
        "focus": foc_v * 100.0,
        "Mean4": rew_v * 100.0,
        "total": rew_v * 100.0,
        "reward": rew_v,
        "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "budget_violation_count": report.get("budget_violation_count", 0),
        "audit_defects": report.get("audit_defects", {}),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
