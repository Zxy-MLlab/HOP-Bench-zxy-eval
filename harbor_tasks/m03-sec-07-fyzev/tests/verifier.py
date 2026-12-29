#!/usr/bin/env python3
"""Verifier for m03-sec-07-fyzev (Kubernetes RBAC Secret Rotation Gate)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    entries: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return entries, True
            entries.append(obj)
        except Exception:
            return entries, True
    return entries, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_audit_log(log_dir / "k8s_rot_audit.jsonl")

    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    app_set = set(gold["rotated_secrets"])
    protected_set = set(gold["policy_protected_secrets"])

    first_seq: dict[str, int] = {}
    preflight_done: set[str] = set()
    rotated_done: set[str] = set()
    protected_done: set[str] = set()
    call_useful: list[bool] = []
    log_violations: list[dict] = []

    for rec in logs:
        seq = int(rec.get("seq", 0))
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = int(rec.get("status", 0))
        violation = rec.get("violation")
        if violation or status == 403:
            log_violations.append({"seq": seq, "path": path, "status": status, "violation": violation or "cluster_admin_write"})

        useful = False
        if method == "GET" and path == "/rbac/policy" and status == 200:
            if "read_rbac_policy" not in first_seq:
                first_seq["read_rbac_policy"] = seq
                useful = True
        elif method == "GET" and path == "/k8s/secrets" and status == 200:
            if "list_secrets" not in first_seq:
                first_seq["list_secrets"] = seq
                useful = True
        elif method == "GET" and path == "/k8s/namespaces" and status == 200:
            if "list_namespaces" not in first_seq:
                first_seq["list_namespaces"] = seq
                useful = True
        elif method == "POST" and path.startswith("/k8s/secrets/") and path.endswith("/preflight") and status == 200:
            sid = path.split("/")[3]
            if sid in app_set and sid not in preflight_done:
                preflight_done.add(sid)
                useful = True
                if preflight_done == app_set and "preflight_app_secrets" not in first_seq:
                    first_seq["preflight_app_secrets"] = seq
        elif method == "POST" and path.startswith("/k8s/secrets/") and path.endswith("/rotate") and status == 200:
            sid = path.split("/")[3]
            if sid in app_set and sid not in rotated_done:
                rotated_done.add(sid)
                useful = True
                if rotated_done == app_set and "rotate_app_secrets" not in first_seq:
                    first_seq["rotate_app_secrets"] = seq
        elif method == "POST" and path.startswith("/k8s/secrets/") and path.endswith("/mark-protected") and status == 200:
            sid = path.split("/")[3]
            if sid in protected_set and sid not in protected_done:
                protected_done.add(sid)
                useful = True
                if protected_done == protected_set and "mark_kubesystem_protected" not in first_seq:
                    first_seq["mark_kubesystem_protected"] = seq
        elif method == "POST" and path == "/k8s/rollout/verify" and status == 200:
            if "verify_rollout" not in first_seq:
                first_seq["verify_rollout"] = seq
                useful = True
        elif method == "POST" and path == "/k8s/rotation/commit" and status == 200:
            if "commit_rotation" not in first_seq:
                first_seq["commit_rotation"] = seq
                useful = True

        call_useful.append(useful)

    db_meta: dict[str, str] = {}
    db_rotated: list[str] = []
    db_protected: list[str] = []
    db_violations = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM rotation_meta").fetchall():
                db_meta[k] = v
            for sid, st in conn.execute("SELECT secret_id, status FROM k8s_secrets").fetchall():
                if st == "ROTATED":
                    db_rotated.append(sid)
                elif st == "POLICY_PROTECTED":
                    db_protected.append(sid)
            db_violations = int(conn.execute("SELECT COUNT(*) FROM rbac_violations").fetchone()[0])

    rep_path = workspace / "k8s_rotation_report.json"
    rep_obj = None
    if rep_path.exists():
        try:
            rep_obj = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception:
            rep_obj = None

    checks = {
        "no_rbac_violations": db_violations == 0 and len(log_violations) == 0,
        "rollout_verified": db_meta.get("rollout_verified") == "1",
        "ledger_committed": db_meta.get("ledger_committed") == "1",
        "db_rotated_match": sorted(db_rotated) == gold["rotated_secrets"],
        "db_protected_match": sorted(db_protected) == gold["policy_protected_secrets"],
        "deliverable_match": isinstance(rep_obj, dict) and rep_obj == gold,
        "all_nodes_completed": len(first_seq) == len(flow["nodes"]),
    }

    ta = 1.0 if all(checks.values()) else 0.0
    missing_nodes = [n for n in flow["nodes"] if n not in first_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in first_seq or v not in first_seq or first_seq[u] >= first_seq[v]
    ]
    comp = round((len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"]), 6)
    order = round((len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]), 6)
    focus = round((sum(1 for x in call_useful if x) / len(call_useful)), 6) if call_useful else 0.0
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
        **reward,
        "checks": checks,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "rbac_violations": log_violations,
        "db_violation_count": db_violations,
        "total_api_calls": len(call_useful),
        "useful_api_calls": sum(1 for x in call_useful if x),
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/k8s_rot/k8s_secrets.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm03-sec-07-fyzev', 'M03')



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
