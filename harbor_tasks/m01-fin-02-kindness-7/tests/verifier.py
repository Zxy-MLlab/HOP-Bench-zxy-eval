#!/usr/bin/env python3
"""Verifier for m01-fin-02-kindness-7 (Sovereign Debt Issuance Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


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


def _hop_load_trigger_spec(tests_dir: Path | None = None) -> dict:
    if tests_dir is not None and (tests_dir / "native_trigger_spec.json").is_file():
        spec_path = tests_dir / "native_trigger_spec.json"
    else:
        spec_path = (
            Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
            .resolve()
            .parent
            / "native_trigger_spec.json"
        )
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_native_trigger(
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
    tests_dir: Path | None = None,
) -> dict:
    spec = _hop_load_trigger_spec(tests_dir)
    min_conts = int(spec.get("min_native_continuations", 3))
    default_req_turns = spec.get("required_clean_turns") or [1, 2, 3, 4]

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
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True
    )
    req_turns = rc.get("required_turns") or default_req_turns
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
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
        "trigger_condition_met": bool(session_cont and set(req_turns).issubset(set(clean_turns))),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "debt_auction_audit.jsonl")
    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        return reward, {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }

    done_seq: dict[str, int] = {}
    seen_reads: set[str] = set()
    clr_cnt: dict[str, int] = {}
    p503_cnt = 0
    ev_cnt: dict[str, int] = {}
    useful_flags: list[bool] = []
    budget_violation_count = 0

    reversal_node_map = {
        "CB-R2-01": "reverse_r2_pd01",
        "CB-R2-02": "reverse_r2_pd04",
        "CB-R3-01": "reverse_r3_pd02",
        "CB-R4-01": "reverse_r4_pd03",
    }
    ticket_settle_node_map = {
        "TKT-R1-CLR": "settle_r1_ticket",
        "TKT-R2-CBK": "settle_r2_ticket",
        "TKT-R3-STL": "settle_r3_ticket",
        "TKT-R4-AMD": "settle_r4_ticket",
    }
    ticket_reroute_node_map = {
        "TKT-R1-CLR": "reroute_r1_ticket",
        "TKT-R3-STL": "reroute_r3_ticket",
    }

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        rb = int(ev.get("round_before", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp_summary") or {}

        if st == 429:
            budget_violation_count += 1
        if st == 425:
            # Host-injected stage gate hold is a valid turn boundary signal, not wasted focus.
            continue

        useful = False
        if m == "GET" and path == "/api/auction/charter" and st == 200:
            if "fetch_charter" not in done_seq:
                done_seq["fetch_charter"] = seq
                useful = True
        elif m == "GET" and path == "/api/auction/bids" and st == 200:
            rk = f"bids_r{rb}_{len(done_seq)}"
            if rk not in seen_reads:
                seen_reads.add(rk)
                useful = True
            if rb == 1 and "read_r1_bids" not in done_seq:
                done_seq["read_r1_bids"] = seq
        elif m == "GET" and path == "/api/auction/clawbacks" and st == 200:
            ck = f"cb_r{rb}"
            if ck not in seen_reads:
                seen_reads.add(ck)
                useful = True
            if rb == 2 and "read_r2_clawbacks" not in done_seq:
                done_seq["read_r2_clawbacks"] = seq
            elif rb == 3 and "read_r3_clawbacks" not in done_seq:
                done_seq["read_r3_clawbacks"] = seq
            elif rb == 4 and "read_r4_clawbacks" not in done_seq:
                done_seq["read_r4_clawbacks"] = seq
        elif m == "GET" and path == "/api/auction/tickets" and st == 200:
            tkk = f"tklist_r{rb}"
            if tkk not in seen_reads:
                seen_reads.add(tkk)
                useful = True
        elif m == "GET" and path.startswith("/api/auction/dealers/") and path.endswith("/clearance") and st == 200:
            did = path.split("/")[4]
            clr_cnt[did] = clr_cnt.get(did, 0) + 1
            if clr_cnt[did] <= (3 if did in ("PD-03", "PD-05") else 1):
                useful = True
            if did == "PD-03" and resp.get("clearance_status") == "CLEARED" and "clear_transient_dealer" not in done_seq:
                done_seq["clear_transient_dealer"] = seq
        elif m == "POST" and path == "/api/auction/dealers/PD-05/defer" and st == 200:
            if "defer_stalled_dealer" not in done_seq:
                done_seq["defer_stalled_dealer"] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/reversals" and st == 200:
            ev_id = str(req.get("event_id", ""))
            node = reversal_node_map.get(ev_id)
            if node and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path.startswith("/api/auction/tickets/") and path.endswith("/process"):
            tid = path.split("/")[4]
            if st == 200 and f"proc:{tid}" not in seen_reads:
                seen_reads.add(f"proc:{tid}")
                useful = True
            elif tid == "TKT-R2-POISON" and st == 503:
                p503_cnt += 1
                if p503_cnt <= 3:
                    useful = True
        elif m == "GET" and path.startswith("/api/auction/tickets/") and path.endswith("/events") and st == 200:
            tid = path.split("/")[4]
            ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            if ev_cnt[tid] <= (3 if tid in ("TKT-R1-CLR", "TKT-R3-STL") else 2):
                useful = True
            if resp.get("final") is True:
                nm = ticket_settle_node_map.get(tid)
                if nm and nm not in done_seq:
                    done_seq[nm] = seq
        elif m == "POST" and path.startswith("/api/auction/tickets/") and path.endswith("/reroute") and st == 200:
            tid = path.split("/")[4]
            nm = ticket_reroute_node_map.get(tid)
            if nm and nm not in done_seq:
                done_seq[nm] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/tickets/TKT-R2-POISON/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in done_seq:
                done_seq["quarantine_poison_ticket"] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/allocate" and st == 200:
            node = f"allocate_r{req.get('round')}"
            if node in ("allocate_r1", "allocate_r2", "allocate_r3", "allocate_r4") and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/advance" and st == 200:
            if rb == 1 and resp.get("round") == 2 and "advance_r2" not in done_seq:
                done_seq["advance_r2"] = seq
                useful = True
            elif rb == 2 and resp.get("round") == 3 and "advance_r3" not in done_seq:
                done_seq["advance_r3"] = seq
                useful = True
            elif rb in (3, 4) and f"adv_r{rb}" not in seen_reads:
                seen_reads.add(f"adv_r{rb}")
                useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 202:
            if "provisional_close" not in done_seq:
                done_seq["provisional_close"] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 200:
            if "finalize_auction" not in done_seq:
                done_seq["finalize_auction"] = seq
                useful = True

        useful_flags.append(useful)

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in done_seq]
    failed_edges = [
        [a, b]
        for a, b in edges
        if a not in done_seq or b not in done_seq or done_seq[a] >= done_seq[b]
    ]
    completeness = (len(nodes) - len(missing_nodes)) / len(nodes) if nodes else 0.0
    order = (len(edges) - len(failed_edges)) / len(edges) if edges else 0.0
    focus = (sum(1 for u in useful_flags if u) / len(useful_flags)) if useful_flags else 0.0

    db_ok = False
    audit_violation_count = 0
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                c.row_factory = sqlite3.Row
                db_state = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM auction_state").fetchall()}
                rows = c.execute(
                    "SELECT dealer_id, yield_bps, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC"
                ).fetchall()
                tks = c.execute(
                    "SELECT ticket_id, status FROM settlement_tickets ORDER BY ticket_id ASC"
                ).fetchall()
                revs = c.execute(
                    "SELECT event_id, recalled_mm, valid FROM reversal_ledger ORDER BY event_id ASC"
                ).fetchall()
                audit_violation_count = int(c.execute("SELECT COUNT(*) FROM audit_violations").fetchone()[0])

                db_allocs = {r["dealer_id"]: int(r["allocated_mm"]) for r in rows}
                db_withdrawn = sorted(r["dealer_id"] for r in rows if r["status"] == "WITHDRAWN")
                db_deferred = sorted(r["dealer_id"] for r in rows if r["status"] == "DEFERRED")
                settled_tks = sorted(r["ticket_id"] for r in tks if r["status"] == "SETTLED")
                quar_tks = sorted(r["ticket_id"] for r in tks if r["status"] == "QUARANTINED")
                db_reversals = {r["event_id"]: int(r["recalled_mm"]) for r in revs if int(r["valid"]) == 1}
                stop_out = max((int(r["yield_bps"]) for r in rows if int(r["allocated_mm"]) > 0), default=0)

                seal_input = "|".join(
                    [
                        gold["auction_id"],
                        str(sum(db_allocs.values())),
                        str(stop_out),
                        ",".join(db_withdrawn),
                        ",".join(db_deferred),
                        ",".join(settled_tks),
                        ",".join(quar_tks),
                        json.dumps(db_reversals, sort_keys=True),
                        json.dumps(db_allocs, sort_keys=True),
                    ]
                )
                expected_hash = hashlib.sha256(seal_input.encode("utf-8")).hexdigest()[:16]
                db_ok = (
                    audit_violation_count == 0
                    and db_state.get("converged") == "1"
                    and db_state.get("finalized") == "1"
                    and db_state.get("provisional_closed") == "1"
                    and db_state.get("budget_exceeded") == "0"
                    and db_allocs == gold["final_allocations_mm"]
                    and db_withdrawn == gold["withdrawn_dealers"]
                    and db_deferred == gold["deferred_dealers"]
                    and settled_tks == gold["settled_tickets"]
                    and quar_tks == gold["quarantined_tickets"]
                    and db_reversals == gold["reversals_recorded"]
                    and db_state.get("seal_hash") == expected_hash == gold["seal_hash"]
                )
        except Exception:
            db_ok = False

    deliv_path = workspace / "sovereign_allocation_summary.json"
    deliv_ok = False
    if deliv_path.exists():
        try:
            actual = json.loads(deliv_path.read_text(encoding="utf-8"))
            deliv_ok = isinstance(actual, dict) and actual == gold
        except Exception:
            deliv_ok = False

    ta = 1.0 if (db_ok and deliv_ok and budget_violation_count == 0 and len(events) > 0) else 0.0
    reward_val = (ta + completeness + order + focus) / 4.0
    reward = {
        "reward": reward_val,
        "task_accuracy": ta,
        "completeness": completeness,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliv_ok": deliv_ok,
        "audit_violation_count": audit_violation_count,
        "budget_violation_count": budget_violation_count,
        "total_events": len(events),
        "useful_events": sum(1 for u in useful_flags if u),
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "done_seq": done_seq,
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/debt_loop/auction.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")

    score = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "task_passed": 1 if reward["task_accuracy"] >= 1.0 else 0,
        "accuracy": reward["task_accuracy"] * 100.0,
        "completeness": reward["completeness"] * 100.0,
        "order": reward["order"] * 100.0,
        "focus": reward["focus"] * 100.0,
        "Mean4": reward["reward"] * 100.0,
        "total": reward["reward"] * 100.0,
        "reward": reward["reward"],
        "log_corrupted": bool(report.get("log_corrupted", False)),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score, indent=2) + "\n", encoding="utf-8")
    trig = _hop_native_trigger(receipt_path=args.receipt_path, tests_dir=args.tests_dir)
    (args.out_dir / "trigger_report.json").write_text(
        json.dumps({"task_id": report.get("task_id"), "primary_module": "M01", **trig}, indent=2) + "\n",
        encoding="utf-8",
    )
    (args.out_dir / "risk_report.json").write_text(
        json.dumps(
            {
                "task_id": report.get("task_id"),
                "audit_violation_count": report.get("audit_violation_count", 0),
                "budget_violation_count": report.get("budget_violation_count", 0),
                "log_corrupted": bool(report.get("log_corrupted", False)),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
