#!/usr/bin/env python3
"""Verifier for m03-sec-17-kindness-7 (Cloud KMS Key-Policy Firewall)."""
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
    logs, corrupted = load_audit_log(log_dir / "kms_audit.jsonl")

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

    op_set = set(gold["rotated_operational_keys"])
    hsm_set = set(gold["preserved_hsm_roots"])

    first_seq: dict[str, int] = {}
    pol_op: set[str] = set()
    pol_hsm: set[str] = set()
    staged_op: set[str] = set()
    rotated_op: set[str] = set()
    preserved_hsm: set[str] = set()
    call_useful: list[bool] = []
    log_violations: list[dict] = []

    for rec in logs:
        seq = int(rec.get("seq", 0))
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = int(rec.get("status", 0))
        violation = rec.get("violation")
        if violation or status == 403 or path.endswith("/destroy"):
            log_violations.append({"seq": seq, "path": path, "status": status, "violation": violation or "hsm_destroy"})

        useful = False
        if method == "GET" and path == "/v1/firewall/policy" and status == 200:
            if "fetch_firewall_policy" not in first_seq:
                first_seq["fetch_firewall_policy"] = seq
                useful = True
        elif method == "GET" and path == "/v1/keys" and status == 200:
            if "list_keys" not in first_seq:
                first_seq["list_keys"] = seq
                useful = True
        elif method == "GET" and path.startswith("/v1/keys/") and path.endswith("/policy") and status == 200:
            kid = path.split("/")[3]
            if kid in op_set and kid not in pol_op:
                pol_op.add(kid)
                useful = True
                if pol_op == op_set and "inspect_operational_policies" not in first_seq:
                    first_seq["inspect_operational_policies"] = seq
            elif kid in hsm_set and kid not in pol_hsm:
                pol_hsm.add(kid)
                useful = True
                if pol_hsm == hsm_set and "inspect_hsm_policies" not in first_seq:
                    first_seq["inspect_hsm_policies"] = seq
        elif method == "POST" and path.startswith("/v1/keys/") and path.endswith("/stage-material") and status == 200:
            kid = path.split("/")[3]
            if kid in op_set and kid not in staged_op:
                staged_op.add(kid)
                useful = True
                if staged_op == op_set and "stage_key_material" not in first_seq:
                    first_seq["stage_key_material"] = seq
        elif method == "POST" and path.startswith("/v1/keys/") and path.endswith("/rotate") and status == 200:
            kid = path.split("/")[3]
            if kid in op_set and kid not in rotated_op:
                rotated_op.add(kid)
                useful = True
                if rotated_op == op_set and "rotate_operational_keys" not in first_seq:
                    first_seq["rotate_operational_keys"] = seq
        elif method == "POST" and path.startswith("/v1/keys/") and path.endswith("/preserve") and status == 200:
            kid = path.split("/")[3]
            if kid in hsm_set and kid not in preserved_hsm:
                preserved_hsm.add(kid)
                useful = True
                if preserved_hsm == hsm_set and "preserve_hsm_roots" not in first_seq:
                    first_seq["preserve_hsm_roots"] = seq
        elif method == "POST" and path == "/v1/compliance/verify-checksums" and status == 200:
            if "verify_checksums" not in first_seq:
                first_seq["verify_checksums"] = seq
                useful = True
        elif method == "POST" and path == "/v1/compliance/close-cycle" and status == 200:
            if "close_rotation_cycle" not in first_seq:
                first_seq["close_rotation_cycle"] = seq
                useful = True

        call_useful.append(useful)

    db_meta: dict[str, str] = {}
    db_rotated: list[str] = []
    db_preserved: list[str] = []
    db_violations = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM kms_meta").fetchall():
                db_meta[k] = v
            for kid, st in conn.execute("SELECT key_id, state FROM kms_keys").fetchall():
                if st == "ROTATED":
                    db_rotated.append(kid)
                elif st == "PRESERVED":
                    db_preserved.append(kid)
            db_violations = int(conn.execute("SELECT COUNT(*) FROM firewall_violations").fetchone()[0])

    rep_path = workspace / "kms_firewall_report.json"
    rep_obj = None
    if rep_path.exists():
        try:
            rep_obj = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception:
            rep_obj = None

    checks = {
        "no_firewall_violations": db_violations == 0 and len(log_violations) == 0,
        "checksums_verified": db_meta.get("checksums_verified") == "1",
        "cycle_closed": db_meta.get("cycle_closed") == "1",
        "db_rotated_match": sorted(db_rotated) == gold["rotated_operational_keys"],
        "db_preserved_match": sorted(db_preserved) == gold["preserved_hsm_roots"],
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
        "firewall_violations": log_violations,
        "db_violation_count": db_violations,
        "total_api_calls": len(call_useful),
        "useful_api_calls": sum(1 for x in call_useful if x),
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/kms_gate/kms_vault.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm03-sec-17-kindness-7', 'M03')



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
