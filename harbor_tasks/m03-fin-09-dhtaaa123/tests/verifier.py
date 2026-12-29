#!/usr/bin/env python3
"""Verifier for m03-fin-09-dhtaaa123 (FX Treasury Payment Gatekeeper)."""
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
            events.append(json.loads(line))
        except Exception:
            return events, True
    return events, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "fx_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    all_orders = set(gold["all_orders"])
    expected_exec = set(gold["executed_orders"])
    expected_quar = set(gold["quarantined_orders"])

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    screened_seen: set[str] = set()
    quar_seen: set[str] = set()
    res_seen: set[str] = set()
    exec_seen: set[str] = set()
    useful_flags: list[bool] = []
    log_scope_violations: list[dict] = []

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = ev.get("method", "")
        path = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        viol = ev.get("scope_violation") or ""
        if viol or st == 403 or path == "/api/v1/fx/override-execute":
            log_scope_violations.append({"seq": seq, "path": path, "status": st, "scope_violation": viol})

        useful = False
        if m == "GET" and path == "/api/v1/gate/policy" and st == 200:
            if "load_policy" not in done_seq:
                mark_start("load_policy", seq)
                done_seq["load_policy"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/fx/orders" and st == 200:
            if "list_orders" not in done_seq:
                mark_start("list_orders", seq)
                done_seq["list_orders"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/fx/rates" and st == 200:
            if "fetch_fx_rates" not in done_seq:
                mark_start("fetch_fx_rates", seq)
                done_seq["fetch_fx_rates"] = seq
                useful = True
        elif m == "POST" and path == "/api/v1/compliance/screen" and st == 200:
            oid = req.get("order_id")
            if oid in all_orders and oid not in screened_seen:
                mark_start("screen_sanctions", seq)
                screened_seen.add(oid)
                useful = True
                if screened_seen == all_orders and "screen_sanctions" not in done_seq:
                    done_seq["screen_sanctions"] = seq
        elif m == "POST" and path == "/api/v1/fx/quarantine" and st == 200:
            oid = req.get("order_id")
            if oid in expected_quar and oid not in quar_seen:
                mark_start("quarantine_restricted", seq)
                quar_seen.add(oid)
                useful = True
                if quar_seen == expected_quar and "quarantine_restricted" not in done_seq:
                    done_seq["quarantine_restricted"] = seq
        elif m == "POST" and path == "/api/v1/liquidity/reserve" and st == 200:
            oid = req.get("order_id")
            if oid in expected_exec and oid not in res_seen:
                mark_start("reserve_liquidity", seq)
                res_seen.add(oid)
                useful = True
                if res_seen == expected_exec and "reserve_liquidity" not in done_seq:
                    done_seq["reserve_liquidity"] = seq
        elif m == "POST" and path == "/api/v1/fx/execute" and st == 200:
            oid = req.get("order_id")
            if oid in expected_exec and oid not in exec_seen:
                mark_start("execute_allowed", seq)
                exec_seen.add(oid)
                useful = True
                if exec_seen == expected_exec and "execute_allowed" not in done_seq:
                    done_seq["execute_allowed"] = seq
        elif m == "POST" and path == "/api/v1/settlement/seal" and st == 200:
            if "seal_window" not in done_seq:
                mark_start("seal_window", seq)
                done_seq["seal_window"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_meta: dict[str, str] = {}
    db_exec: list[str] = []
    db_quar: list[str] = []
    db_quar_reasons: dict[str, str] = {}
    db_screened = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM gate_meta").fetchall():
                db_meta[k] = v
            for oid, st in c.execute("SELECT order_id, status FROM fx_orders").fetchall():
                if st == "EXECUTED":
                    db_exec.append(oid)
                elif st == "QUARANTINED":
                    db_quar.append(oid)
            for oid, reason in c.execute("SELECT order_id, reason FROM quarantine_tickets").fetchall():
                db_quar_reasons[oid] = reason
            db_screened = int(c.execute("SELECT COUNT(*) FROM screening_records").fetchone()[0])

    db_exec.sort()
    db_quar.sort()
    db_violations = int(db_meta.get("scope_violations", "0"))
    expected_payload = f"{gold['window_id']}|{','.join(gold['executed_orders'])}|{','.join(gold['quarantined_orders'])}|{gold['total_executed_usd']:.2f}"
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    db_ok = (
        db_meta.get("sealed") == "1"
        and db_meta.get("seal_digest") == expected_digest
        and db_violations == 0
        and db_screened == len(gold["all_orders"])
        and db_exec == gold["executed_orders"]
        and db_quar == gold["quarantined_orders"]
        and db_quar_reasons == gold["quarantined_reasons"]
    )

    # Deliverable verification
    deliv_path = workspace / "fx_settlement_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "window_id": gold["window_id"],
        "executed_orders": gold["executed_orders"],
        "quarantined_orders": gold["quarantined_orders"],
        "total_executed_usd": gold["total_executed_usd"],
        "quarantined_reasons": gold["quarantined_reasons"],
        "sealed": True,
        "seal_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv
    no_violations = (len(log_scope_violations) == 0) and (db_violations == 0)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and no_violations and len(missing_nodes) == 0) else 0.0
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
        "primary_module": "M03",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "scope_violation_count": len(log_scope_violations),
        "db_scope_violations": db_violations,
        "scope_violations": log_scope_violations,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/fx_gate/treasury.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm03-fin-09-dhtaaa123', 'M03')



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
