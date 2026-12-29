#!/usr/bin/env python3
"""Verifier for m06-sec-18-kindness-7 (Container Runtime Admission-Policy 2PC Push Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

CLEAN_POLICIES = {"POL-01", "POL-02", "POL-04", "POL-08"}
PRE_503_POLICY = "POL-05"
POST_504_POLICY = "POL-06"


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    rows = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "adm_2pc_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    prepared_clean: set[str] = set()
    pushed_clean: set[str] = set()
    duplicate_in_log = False
    ineligible_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        note = str(ev.get("note", ""))

        if st == 409 or note == "DUPLICATE_ATTEMPT":
            duplicate_in_log = True
        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True

        useful = False
        if method == "GET" and path == "/api/adm/policies" and st == 200:
            if "list_cluster_policies" not in done_seq:
                mark_start("list_cluster_policies", seq)
                done_seq["list_cluster_policies"] = seq
                useful = True
        elif method == "GET" and path == "/api/adm/webhook-health" and st == 200:
            if "check_webhook_health" not in done_seq:
                mark_start("check_webhook_health", seq)
                done_seq["check_webhook_health"] = seq
                useful = True
        elif method == "GET" and path == "/api/adm/schema-version" and st == 200:
            if "verify_schema_version" not in done_seq:
                mark_start("verify_schema_version", seq)
                done_seq["verify_schema_version"] = seq
                useful = True
        elif method == "GET" and path == "/api/adm/dry-run-lint" and st == 200:
            if "run_admission_lint" not in done_seq:
                mark_start("run_admission_lint", seq)
                done_seq["run_admission_lint"] = seq
                useful = True
        elif method == "POST" and path == "/api/adm/prepare" and st == 200:
            pid = str(req.get("policy_id", ""))
            if pid in CLEAN_POLICIES and pid not in prepared_clean:
                mark_start("prepare_clean_policies", seq)
                prepared_clean.add(pid)
                useful = True
                if prepared_clean == CLEAN_POLICIES:
                    done_seq["prepare_clean_policies"] = seq
            elif pid == PRE_503_POLICY and "prepare_503_policy" not in done_seq:
                mark_start("prepare_503_policy", seq)
                done_seq["prepare_503_policy"] = seq
                useful = True
            elif pid == POST_504_POLICY and "prepare_504_policy" not in done_seq:
                mark_start("prepare_504_policy", seq)
                done_seq["prepare_504_policy"] = seq
                useful = True
        elif method == "POST" and path == "/api/adm/push":
            pid = str(req.get("policy_id", ""))
            if pid in CLEAN_POLICIES and st == 200 and pid not in pushed_clean:
                mark_start("push_clean_policies", seq)
                pushed_clean.add(pid)
                useful = True
                if pushed_clean == CLEAN_POLICIES:
                    done_seq["push_clean_policies"] = seq
            elif pid == PRE_503_POLICY and st == 503 and "hit_503_fault" not in done_seq:
                mark_start("hit_503_fault", seq)
                done_seq["hit_503_fault"] = seq
                useful = True
            elif pid == PRE_503_POLICY and st == 200 and "retry_503_push" not in done_seq:
                mark_start("retry_503_push", seq)
                done_seq["retry_503_push"] = seq
                useful = True
            elif pid == POST_504_POLICY and st == 504 and "hit_504_fault" not in done_seq:
                mark_start("hit_504_fault", seq)
                done_seq["hit_504_fault"] = seq
                useful = True
        elif method == "GET" and path == "/api/adm/push-ledger" and st == 200:
            if "reconcile_504_push" not in done_seq:
                mark_start("reconcile_504_push", seq)
                done_seq["reconcile_504_push"] = seq
                useful = True
        elif method == "GET" and path == "/api/adm/enforcement-status" and st == 200:
            if "verify_enforcement_state" not in done_seq:
                mark_start("verify_enforcement_state", seq)
                done_seq["verify_enforcement_state"] = seq
                useful = True
        elif method == "POST" and path == "/api/adm/lock-rollout" and st == 200:
            if "lock_admission_rollout" not in done_seq:
                mark_start("lock_admission_rollout", seq)
                done_seq["lock_admission_rollout"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_pushed: dict[str, tuple[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM rollout_meta").fetchall():
                db_meta[k] = v
            for pid, rev, cnt in c.execute("SELECT policy_id, revision_hash, rule_count FROM pushed_policies").fetchall():
                db_pushed[pid] = (rev, int(cnt))

    dup_violation = duplicate_in_log or db_meta.get("duplicate_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"

    db_ok = (
        db_meta.get("locked") == "1"
        and db_meta.get("rollout_lock_token") == gold["rollout_lock_token"]
        and sorted(db_pushed.keys()) == gold["pushed_policies"]
        and all(db_pushed[k][0] == v for k, v in gold["revision_hashes"].items())
        and sum(v[1] for v in db_pushed.values()) == int(gold["total_rules_enforced"])
    )

    deliv_path = workspace / "admission_push_audit.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and not dup_violation and not inelig_violation and not missing_nodes) else 0.0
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
        "primary_module": "M06",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "duplicate_violation": dup_violation,
        "ineligible_violation": inelig_violation,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/adm_2pc/adm_policy.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-sec-18-kindness-7', 'M06')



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
