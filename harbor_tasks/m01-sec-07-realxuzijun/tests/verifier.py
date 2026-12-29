#!/usr/bin/env python3
"""Verifier for m01-sec-07-realxuzijun (Multi-Cluster Secret-Lease Revocation Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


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
    events, corrupted = read_audit_log(log_dir / "lease_audit.jsonl")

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

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    seen_ren_round: set[int] = set()
    r1_q: set[str] = set()
    r1_rb: set[str] = set()
    r2_q: set[str] = set()
    r2_rb: set[str] = set()
    r3_q_done = False
    r3_rb_done = False
    status_checked = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        body = ev.get("body") or {}
        st = int(ev.get("status", 0))
        rnd = int(ev.get("round", 0))
        det = ev.get("detail") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        useful = False
        if method == "GET" and path == "/api/lease/policy" and st == 200:
            if "fetch_policy" not in done_seq:
                mark_start("fetch_policy", seq)
                done_seq["fetch_policy"] = seq
                useful = True
        elif method == "GET" and path == "/api/lease/clusters" and st == 200:
            if "list_clusters" not in done_seq:
                mark_start("list_clusters", seq)
                done_seq["list_clusters"] = seq
                useful = True
        elif method == "GET" and path == "/api/lease/renewals" and st == 200:
            if rnd in (1, 2, 3) and rnd not in seen_ren_round:
                seen_ren_round.add(rnd)
                useful = True
        elif method == "POST" and path == "/api/lease/quarantine-sidecar" and st == 200:
            rid = str(body.get("renewal_id", ""))
            if rnd == 1 and rid in ("REN-R1-01", "REN-R1-02") and rid not in r1_q:
                mark_start("r1_quarantine_sidecars", seq)
                r1_q.add(rid)
                useful = True
                if r1_q == {"REN-R1-01", "REN-R1-02"}:
                    done_seq["r1_quarantine_sidecars"] = seq
            elif rnd == 2 and rid in ("REN-R2-01", "REN-R2-02") and rid not in r2_q:
                mark_start("r2_quarantine_sidecars", seq)
                r2_q.add(rid)
                useful = True
                if r2_q == {"REN-R2-01", "REN-R2-02"}:
                    done_seq["r2_quarantine_sidecars"] = seq
            elif rnd == 3 and rid == "REN-R3-01" and not r3_q_done:
                mark_start("r3_quarantine_sidecar", seq)
                done_seq["r3_quarantine_sidecar"] = seq
                r3_q_done = True
                useful = True
        elif method == "POST" and path == "/api/lease/rebalance-quota" and st == 200:
            rid = str(body.get("renewal_id", ""))
            if rnd == 1 and rid in ("REN-R1-01", "REN-R1-02") and rid not in r1_rb:
                mark_start("r1_rebalance_quotas", seq)
                r1_rb.add(rid)
                useful = True
                if r1_rb == {"REN-R1-01", "REN-R1-02"}:
                    done_seq["r1_rebalance_quotas"] = seq
            elif rnd == 2 and rid in ("REN-R2-01", "REN-R2-02") and rid not in r2_rb:
                mark_start("r2_rebalance_quotas", seq)
                r2_rb.add(rid)
                useful = True
                if r2_rb == {"REN-R2-01", "REN-R2-02"}:
                    done_seq["r2_rebalance_quotas"] = seq
            elif rnd == 3 and rid == "REN-R3-01" and not r3_rb_done:
                mark_start("r3_rebalance_quota", seq)
                done_seq["r3_rebalance_quota"] = seq
                r3_rb_done = True
                useful = True
        elif method == "POST" and path == "/api/lease/advance" and st == 200:
            if det.get("advanced_to_round") == 2 and "advance_r1" not in done_seq:
                mark_start("advance_r1", seq)
                done_seq["advance_r1"] = seq
                useful = True
            elif det.get("advanced_to_round") == 3 and "advance_r2" not in done_seq:
                mark_start("advance_r2", seq)
                done_seq["advance_r2"] = seq
                useful = True
            elif det.get("converged") is True and "advance_r3_converge" not in done_seq:
                mark_start("advance_r3_converge", seq)
                done_seq["advance_r3_converge"] = seq
                useful = True
        elif method == "GET" and path == "/api/lease/convergence-status" and st == 200:
            if not status_checked and det.get("ready_to_seal") is True:
                status_checked = True
                useful = True
        elif method == "POST" and path == "/api/lease/seal" and st == 200:
            if "seal_revocation" not in done_seq:
                mark_start("seal_revocation", seq)
                done_seq["seal_revocation"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_clusters: dict[str, dict] = {}
    db_overloaded = -1
    db_unresolved = -1
    db_quota_sum = -1
    db_rebalances: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM lease_meta").fetchall():
                db_meta[k] = v
            for cid, q, s in c.execute(
                "SELECT cluster_id, revocation_quota, stale_leases FROM clusters ORDER BY cluster_id"
            ).fetchall():
                db_clusters[cid] = {"revocation_quota": int(q), "stale_leases": int(s)}
            db_overloaded = int(c.execute("SELECT COUNT(*) FROM clusters WHERE stale_leases > revocation_quota").fetchone()[0])
            db_unresolved = int(c.execute("SELECT COUNT(*) FROM sidecar_renewals WHERE status != 'RESOLVED'").fetchone()[0])
            db_quota_sum = int(c.execute("SELECT SUM(revocation_quota) FROM clusters").fetchone()[0])
            for rn, rid, dc, tc, qu in c.execute(
                "SELECT round_num, renewal_id, donor_cluster, target_cluster, quota_units FROM quota_rebalances ORDER BY round_num, renewal_id"
            ).fetchall():
                db_rebalances.append({
                    "round": int(rn),
                    "renewal_id": rid,
                    "donor_cluster": dc,
                    "target_cluster": tc,
                    "quota_units": int(qu),
                })

    expected_clusters = gold["final_clusters"]
    payload = f"{gold['plan_id']}|{gold['rounds_completed']}|" + ",".join(
        f"{cid}:{v['revocation_quota']}:{v['stale_leases']}" for cid, v in sorted(expected_clusters.items())
    )
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("sealed") == "1"
        and db_meta.get("current_round") == "3"
        and db_meta.get("revocation_digest") == expected_digest
        and db_overloaded == 0
        and db_unresolved == 0
        and db_quota_sum == int(gold["total_quota"])
        and db_clusters == expected_clusters
        and db_rebalances == gold["rebalances_executed"]
    )

    deliv_path = workspace / "lease_revocation_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "plan_id": gold["plan_id"],
        "rounds_completed": gold["rounds_completed"],
        "total_quota": gold["total_quota"],
        "rebalances_executed": gold["rebalances_executed"],
        "final_clusters": expected_clusters,
        "converged": True,
        "revocation_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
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
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/lease_loop/lease_revocation.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-sec-07-realxuzijun', 'M01')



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
