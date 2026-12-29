#!/usr/bin/env python3
"""Verifier for m07-ops-02-wrqgh (Multi-AZ Database Failover Readiness & Replica Lag Gate)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def evaluate(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, log_corrupted = load_audit_log(hop_log_dir / "audit.jsonl")

    if log_corrupted:
        reward_obj = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M07",
            "log_corrupted": True,
            "scores": reward_obj,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
        }
        return reward_obj, report

    meta: dict[str, str] = {}
    shards: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM failover_meta").fetchall():
                meta[k] = v
            for sid, paz, saz, plsn, slsn, lag, prom, res, tid in conn.execute(
                """
                SELECT shard_id, primary_az, standby_az, primary_lsn, standby_lsn, lag_ms, promoted, resynced, trace_id
                FROM shard_state
                """
            ).fetchall():
                shards[sid] = {
                    "primary_az": paz,
                    "standby_az": saz,
                    "primary_lsn": int(plsn),
                    "standby_lsn": int(slsn),
                    "lag_ms": int(lag),
                    "promoted": bool(prom),
                    "resynced": bool(res),
                    "trace_id": tid,
                }

    deliverable_path = workspace / "az_failover_signoff_report.json"
    deliverable = None
    if deliverable_path.exists():
        try:
            deliverable = json.loads(deliverable_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None

    first_seen: dict[str, int] = {}
    useful_flags: list[bool] = []

    for rec in logs:
        seq = int(rec.get("seq", 0))
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = int(rec.get("status", 0))
        detail = rec.get("detail") or {}
        useful = False

        if method == "GET" and path == "/api/failover/policy" and status == 200:
            first_seen.setdefault("fetch_failover_policy", seq)
            useful = True
        elif method == "GET" and path == "/api/failover/shards" and status == 200:
            first_seen.setdefault("list_db_shards", seq)
            useful = True
        elif method == "GET" and path == "/api/failover/lag-metrics" and status == 200:
            first_seen.setdefault("fetch_lag_metrics", seq)
            useful = True
        elif method == "POST" and path == "/api/failover/catchup" and status == 200:
            first_seen.setdefault("catchup_lagging_shards", seq)
            useful = True
        elif method == "POST" and path == "/api/failover/validate-lag" and status == 200:
            first_seen.setdefault("validate_lag_gate", seq)
            useful = True
        elif method == "POST" and path == "/api/failover/promote" and status == 200:
            first_seen.setdefault("submit_promotion_plan", seq)
            useful = True
        elif method == "GET" and path == "/api/failover/readback" and status == 200:
            rb_status = detail.get("readback_status")
            if rb_status == "DRIFT_DETECTED":
                first_seen.setdefault("readback_post_promotion", seq)
                useful = True
            elif rb_status == "CONVERGED":
                first_seen.setdefault("readback_post_resync", seq)
                useful = True
        elif method == "GET" and path == f"/api/failover/shards/{gold['resynced_shard']}/lag-trace" and status == 200:
            first_seen.setdefault("inspect_lag_trace", seq)
            useful = True
        elif method == "POST" and path == "/api/failover/resync" and status == 200:
            if detail.get("shard_id") == gold["resynced_shard"] and detail.get("trace_id") == gold["trace_id"]:
                first_seen.setdefault("resync_drifted_replica", seq)
                useful = True
        elif method == "GET" and path == "/api/failover/gate-check" and status == 200 and detail.get("passed") is True:
            first_seen.setdefault("verify_signoff_gate", seq)
            useful = True
        elif method == "POST" and path == "/api/failover/signoff" and status == 200:
            first_seen.setdefault("close_maintenance_signoff", seq)
            useful = True

        useful_flags.append(useful)

    final_lsns_db = {sid: row["primary_lsn"] for sid, row in shards.items()}
    all_converged_db = (
        len(shards) == 8
        and all(
            row["primary_az"] == gold["active_primary_az"]
            and row["promoted"]
            and row["primary_lsn"] == row["standby_lsn"]
            and row["lag_ms"] <= 250
            for row in shards.values()
        )
    )
    db_matches_gold = (
        all_converged_db
        and final_lsns_db == gold["final_lsns"]
        and shards.get(gold["resynced_shard"], {}).get("resynced") is True
        and shards.get(gold["resynced_shard"], {}).get("trace_id") == gold["trace_id"]
        and meta.get("catchup_done") == "1"
        and meta.get("lag_validated") == "1"
        and meta.get("promoted") == "1"
        and meta.get("resync_done") == "1"
        and meta.get("readback_converged") == "1"
        and meta.get("gate_passed") == "1"
        and meta.get("signed_off") == "1"
        and meta.get("signoff_digest") == gold["signoff_digest"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_deliverable"]
    readback_gate_verified = (
        "readback_post_promotion" in first_seen
        and "resync_drifted_replica" in first_seen
        and "readback_post_resync" in first_seen
        and "verify_signoff_gate" in first_seen
        and "close_maintenance_signoff" in first_seen
        and first_seen["readback_post_promotion"] < first_seen["resync_drifted_replica"] < first_seen["readback_post_resync"] < first_seen["verify_signoff_gate"] < first_seen["close_maintenance_signoff"]
    )

    task_accuracy = 1.0 if (db_matches_gold and deliverable_matches and readback_gate_verified) else 0.0

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in first_seen]
    failed_edges = [
        [u, v]
        for u, v in edges
        if u not in first_seen or v not in first_seen or first_seen[u] >= first_seen[v]
    ]

    completeness = round((len(nodes) - len(missing_nodes)) / len(nodes), 6) if nodes else 0.0
    order = round((len(edges) - len(failed_edges)) / len(edges), 6) if edges else 0.0
    focus = round(sum(1 for f in useful_flags if f) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((task_accuracy + completeness + order + focus) / 4.0, 6)

    reward_obj = {
        "reward": overall,
        "task_accuracy": task_accuracy,
        "completeness": completeness,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M07",
        "log_corrupted": False,
        "scores": reward_obj,
        "checks": {
            "db_matches_gold": db_matches_gold,
            "deliverable_matches": deliverable_matches,
            "readback_gate_verified": readback_gate_verified,
            "all_converged_db": all_converged_db,
            "signed_off": meta.get("signed_off") == "1",
        },
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_logged_calls": len(useful_flags),
        "useful_calls": sum(1 for f in useful_flags if f),
    }
    return reward_obj, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/az_failover/failover.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-ops-02-wrqgh', 'M07')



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
