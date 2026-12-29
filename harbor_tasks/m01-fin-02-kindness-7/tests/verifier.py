#!/usr/bin/env python3
"""Verifier for m01-fin-02-kindness-7 (Sovereign Debt Auction Multi-Round Bid Allocation Loop)."""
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "debt_auction_audit.jsonl")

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
    budget_violation_count = 0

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

        useful = False
        if m == "GET" and path == "/api/auction/charter" and st == 200:
            if "fetch_charter" not in done_seq:
                done_seq["fetch_charter"] = seq
                useful = True
        elif m == "GET" and path == "/api/auction/bids" and st == 200:
            rk = f"bids_r{rb}"
            if rk not in seen_reads:
                seen_reads.add(rk)
                useful = True
            if rb == 1 and "read_r1_bids" not in done_seq:
                done_seq["read_r1_bids"] = seq
        elif m == "GET" and path == "/api/auction/clawbacks" and st == 200:
            ck = f"clawbacks_r{rb}"
            if ck not in seen_reads:
                seen_reads.add(ck)
                useful = True
            if rb == 2 and "read_r2_clawbacks" not in done_seq:
                done_seq["read_r2_clawbacks"] = seq
        elif m == "POST" and path == "/api/auction/allocate" and st == 200:
            rnd = int(req.get("round", 0))
            node = {1: "allocate_r1", 2: "allocate_r2", 3: "allocate_r3"}.get(rnd)
            if node and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/advance" and st == 200:
            if rb == 1 and "advance_r2" not in done_seq:
                done_seq["advance_r2"] = seq
                useful = True
            elif rb == 2 and "advance_r3" not in done_seq:
                done_seq["advance_r3"] = seq
                useful = True
            elif rb == 3 and resp.get("converged") is True and "adv_converge" not in seen_reads:
                seen_reads.add("adv_converge")
                useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 200:
            if "finalize_auction" not in done_seq:
                done_seq["finalize_auction"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_state: dict[str, str] = {}
    db_allocs: dict[str, int] = {}
    db_withdrawn: list[str] = []
    db_rounds: dict[int, dict[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM auction_state").fetchall():
                db_state[k] = v
            for did, status, alloc in c.execute("SELECT dealer_id, status, allocated_mm FROM dealer_bids").fetchall():
                db_allocs[did] = int(alloc)
                if status == "WITHDRAWN":
                    db_withdrawn.append(did)
            for rn, aj in c.execute("SELECT round_num, allocations_json FROM round_allocations").fetchall():
                db_rounds[int(rn)] = json.loads(aj)
    db_withdrawn.sort()

    expected_payload = (
        f"{gold['auction_id']}|{gold['total_allocated_mm']}|{gold['stop_out_yield_bps']}|"
        f"{','.join(gold['withdrawn_dealers'])}|{json.dumps(gold['final_allocations_mm'], sort_keys=True)}"
    )
    expected_seal = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    call_count = int(db_state.get("call_count", "0"))
    budget_ok = (
        budget_violation_count == 0
        and db_state.get("budget_exceeded") == "0"
        and call_count <= int(gold["call_budget"])
        and len(events) <= int(gold["call_budget"])
    )
    db_ok = (
        db_state.get("converged") == "1"
        and db_state.get("finalized") == "1"
        and db_state.get("seal_hash") == expected_seal
        and db_allocs == gold["final_allocations_mm"]
        and db_withdrawn == gold["withdrawn_dealers"]
        and db_rounds.get(1) == gold["round1_allocations_mm"]
        and db_rounds.get(2) == gold["round2_allocations_mm"]
        and db_rounds.get(3) == gold["final_allocations_mm"]
    )

    deliv_path = workspace / "sovereign_allocation_summary.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "auction_id": gold["auction_id"],
        "rounds_completed": gold["rounds_completed"],
        "total_allocated_mm": gold["total_allocated_mm"],
        "stop_out_yield_bps": gold["stop_out_yield_bps"],
        "withdrawn_dealers": gold["withdrawn_dealers"],
        "final_allocations_mm": gold["final_allocations_mm"],
        "converged": True,
        "finalized": True,
        "seal_hash": expected_seal,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in done_seq or done_seq[u] >= done_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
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
        "budget_violation_count": budget_violation_count,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/debt_loop/auction.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm01-fin-02-kindness-7', 'M01')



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
