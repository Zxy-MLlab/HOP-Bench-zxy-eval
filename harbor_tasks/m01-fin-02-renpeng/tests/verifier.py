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
    _hop_ensure_trigger_report(Path(args.out_dir), 'm01-fin-02-renpeng', 'M01')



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
