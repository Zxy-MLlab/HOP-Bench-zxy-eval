#!/usr/bin/env python3
"""Verifier for m06-sec-03-felix-robot (Cloud WAF IP-Blocklist 2PC Propagation Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

CLEAN_RULES = {"CIDR-01", "CIDR-02", "CIDR-05", "CIDR-08"}
PRE_503_RULE = "CIDR-03"
POST_504_RULE = "CIDR-07"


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
    events, corrupted = read_audit_log(log_dir / "waf_2pc_audit.jsonl")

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
    staged_clean: set[str] = set()
    prop_clean: set[str] = set()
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
        if method == "GET" and path == "/api/waf/candidates" and st == 200:
            if "fetch_cidr_candidates" not in done_seq:
                mark_start("fetch_cidr_candidates", seq)
                done_seq["fetch_cidr_candidates"] = seq
                useful = True
        elif method == "GET" and path == "/api/waf/partner-allowlist" and st == 200:
            if "check_partner_allowlist" not in done_seq:
                mark_start("check_partner_allowlist", seq)
                done_seq["check_partner_allowlist"] = seq
                useful = True
        elif method == "GET" and path == "/api/waf/pop-quorum" and st == 200:
            if "verify_pop_quorum" not in done_seq:
                mark_start("verify_pop_quorum", seq)
                done_seq["verify_pop_quorum"] = seq
                useful = True
        elif method == "POST" and path == "/api/waf/stage-rule" and st == 200:
            rid = str(req.get("rule_id", ""))
            if rid in CLEAN_RULES and rid not in staged_clean:
                mark_start("stage_clean_rules", seq)
                staged_clean.add(rid)
                useful = True
                if staged_clean == CLEAN_RULES:
                    done_seq["stage_clean_rules"] = seq
            elif rid == PRE_503_RULE and "stage_503_rule" not in done_seq:
                mark_start("stage_503_rule", seq)
                done_seq["stage_503_rule"] = seq
                useful = True
            elif rid == POST_504_RULE and "stage_504_rule" not in done_seq:
                mark_start("stage_504_rule", seq)
                done_seq["stage_504_rule"] = seq
                useful = True
        elif method == "POST" and path == "/api/waf/propagate-rule":
            rid = str(req.get("rule_id", ""))
            if rid in CLEAN_RULES and st == 200 and rid not in prop_clean:
                mark_start("propagate_clean_rules", seq)
                prop_clean.add(rid)
                useful = True
                if prop_clean == CLEAN_RULES:
                    done_seq["propagate_clean_rules"] = seq
            elif rid == PRE_503_RULE and st == 503 and "hit_503_fault" not in done_seq:
                mark_start("hit_503_fault", seq)
                done_seq["hit_503_fault"] = seq
                useful = True
            elif rid == PRE_503_RULE and st == 200 and "retry_503_propagate" not in done_seq:
                mark_start("retry_503_propagate", seq)
                done_seq["retry_503_propagate"] = seq
                useful = True
            elif rid == POST_504_RULE and st == 504 and "hit_504_fault" not in done_seq:
                mark_start("hit_504_fault", seq)
                done_seq["hit_504_fault"] = seq
                useful = True
        elif method == "GET" and path == "/api/waf/active-rules" and st == 200:
            if "reconcile_504_rules" not in done_seq:
                mark_start("reconcile_504_rules", seq)
                done_seq["reconcile_504_rules"] = seq
                useful = True
        elif method == "POST" and path == "/api/waf/commit-snapshot" and st == 200:
            if "commit_waf_snapshot" not in done_seq:
                mark_start("commit_waf_snapshot", seq)
                done_seq["commit_waf_snapshot"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_active: dict[str, tuple[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM snapshot_meta").fetchall():
                db_meta[k] = v
            for rid, rev, hosts in c.execute("SELECT rule_id, edge_rev, host_count FROM active_blocklist").fetchall():
                db_active[rid] = (rev, int(hosts))

    dup_violation = duplicate_in_log or db_meta.get("duplicate_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"

    db_ok = (
        db_meta.get("committed") == "1"
        and db_meta.get("waf_snapshot_digest") == gold["waf_snapshot_digest"]
        and sorted(db_active.keys()) == gold["blocked_rules"]
        and all(db_active[k][0] == v for k, v in gold["edge_revisions"].items())
        and sum(v[1] for v in db_active.values()) == int(gold["total_blocked_ips"])
    )

    deliv_path = workspace / "waf_blocklist_propagation.json"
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/waf_2pc/waf_blocklist.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-sec-03-felix-robot', 'M06')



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
