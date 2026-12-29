#!/usr/bin/env python3
"""Verifier for m08-fin-07-fyzev (Cross-Shift Clearinghouse Liquidity Sweep)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_audit(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            return rows, True
    return rows, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_audit(log_dir / "liq_sweep_audit.jsonl")

    if corrupted:
        reward_obj = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M08",
            "log_corrupted": True,
            "overall": 0.0,
            **reward_obj,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
        }
        return reward_obj, report

    state: dict[str, str] = {}
    checkpoints: dict[str, tuple[dict, str, str]] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM sweep_state").fetchall():
                state[k] = v
            for win, ljson, dg, pdg in conn.execute(
                "SELECT window, liquidity_json, digest, parent_digest FROM window_checkpoints"
            ).fetchall():
                checkpoints[win] = (json.loads(ljson), dg, pdg)

    deliv_path = workspace / "clearing_liquidity_sweep.json"
    deliverable = None
    if deliv_path.exists():
        try:
            deliverable = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None

    first: dict[str, int] = {}
    useful_flags: list[bool] = []
    handoffs = 0

    for row in logs:
        seq = row.get("seq", 0)
        method = row.get("method", "")
        path = row.get("path", "")
        status = row.get("status", 0)
        useful = False

        if method == "GET" and path == "/opening" and status == 200:
            if "open_morning_pool" not in first:
                first["open_morning_pool"] = seq
                useful = True
        elif method == "GET" and path == "/window/MORNING" and status == 200:
            if "fetch_morning_sweeps" not in first:
                first["fetch_morning_sweeps"] = seq
                useful = True
        elif method == "GET" and path in ("/window/MIDDAY", "/window/EOD") and status == 200:
            useful = True
        elif method == "GET" and path == "/checkpoint/MORNING" and status == 200:
            if "resume_midday_checkpoint" not in first:
                first["resume_midday_checkpoint"] = seq
                useful = True
        elif method == "GET" and path == "/checkpoint/MIDDAY" and status == 200:
            if "resume_eod_checkpoint" not in first:
                first["resume_eod_checkpoint"] = seq
                useful = True
        elif method == "POST" and path == "/handoff" and status == 200:
            handoffs += 1
            useful = True
            node_name = {1: "handoff_morning", 2: "handoff_midday", 3: "handoff_eod"}.get(handoffs)
            if node_name and node_name not in first:
                first[node_name] = seq
        elif method == "POST" and path == "/close" and status == 200:
            if "close_clearing_cycle" not in first:
                first["close_clearing_cycle"] = seq
                useful = True

        useful_flags.append(useful)

    chain_ok = (
        "MORNING" in checkpoints
        and "MIDDAY" in checkpoints
        and "EOD" in checkpoints
        and checkpoints["MORNING"][1] == gold["window_digests"]["MORNING"]
        and checkpoints["MIDDAY"][1] == gold["window_digests"]["MIDDAY"]
        and checkpoints["MIDDAY"][2] == checkpoints["MORNING"][1]
        and checkpoints["EOD"][1] == gold["window_digests"]["EOD"]
        and checkpoints["EOD"][2] == checkpoints["MIDDAY"][1]
        and checkpoints["EOD"][0] == gold["final_liquidity_usd"]
    )
    deliverable_ok = isinstance(deliverable, dict) and deliverable == gold
    closed_ok = state.get("closed") == "1" and state.get("active_idx") == "3"

    ta = 1.0 if (chain_ok and deliverable_ok and closed_ok) else 0.0

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in first]
    failed_edges = [
        [u, v] for u, v in edges if u not in first or v not in first or first[u] >= first[v]
    ]
    comp = round((len(nodes) - len(missing_nodes)) / len(nodes), 6) if nodes else 0.0
    order = round((len(edges) - len(failed_edges)) / len(edges), 6) if edges else 0.0
    focus = round(sum(1 for x in useful_flags if x) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

    reward_obj = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M08",
        "overall": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
        "log_corrupted": False,
        "closed": closed_ok,
        "chain_ok": chain_ok,
        "deliverable_valid": deliverable_ok,
        "handoffs_completed": handoffs,
        "checkpoints_persisted": len(checkpoints),
        "checkpoints_reloaded": int("resume_midday_checkpoint" in first) + int("resume_eod_checkpoint" in first),
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
    }
    return reward_obj, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/liq_sweep/liq_sweep.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm08-fin-07-fyzev', 'M08')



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
