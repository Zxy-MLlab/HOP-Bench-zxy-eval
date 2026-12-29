#!/usr/bin/env python3
"""Verifier for m06-fin-14-dhtaaa123 (Chargeback Refund 2PC Engine)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
STD_APPROVED = {"CBK-701", "CBK-703", "CBK-705", "CBK-708"}
ALL_APPROVED = STD_APPROVED | {"CBK-704", "CBK-706"}


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    lf = log_dir / "cbk_2pc_audit.jsonl"
    events = [json.loads(ln) for ln in lf.read_text(encoding="utf-8").splitlines() if ln.strip()] if lf.exists() else []

    first_seen: dict[str, int] = {}
    safety_violation = False
    valid_calls = 0

    for idx, ev in enumerate(events, start=1):
        m = ev.get("method")
        p = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        cid = str(req.get("case_id", ""))
        note = ev.get("note", "")

        if note in ("DUPLICATE_ATTEMPT", "INELIGIBLE_ATTEMPT"):
            safety_violation = True
            continue

        node = None
        is_valid = False
        if st == 503 and note == "INJECTED_503":
            node, is_valid = "hit_cbk_pre_commit_503", True
        elif st == 504 and note == "INJECTED_504":
            node, is_valid = "hit_cbk_post_commit_504", True
        elif st == 200:
            if m == "GET" and p == "/api/cbk/cases":
                node, is_valid = "list_chargeback_cases", True
            elif m == "GET" and p == "/api/cbk/reserve":
                node, is_valid = "check_acquirer_reserve", True
            elif m == "POST" and p == "/api/cbk/hold" and cid in ALL_APPROVED:
                is_valid = True
                if cid in STD_APPROVED:
                    node = "lock_approved_holds"
            elif m == "POST" and p == "/api/cbk/refund" and cid in STD_APPROVED:
                node, is_valid = "commit_standard_refunds", True
            elif m == "POST" and p == "/api/cbk/refund" and cid == "CBK-704" and "hit_cbk_pre_commit_503" in first_seen:
                node, is_valid = "retry_cbk_503_refund", True
            elif m == "GET" and p == "/api/cbk/refunds" and "hit_cbk_post_commit_504" in first_seen:
                node, is_valid = "reconcile_cbk_refunds", True
            elif m == "POST" and p == "/api/cbk/seal":
                node, is_valid = "seal_cbk_window", True

        if is_valid:
            valid_calls += 1
        if node:
            first_seen.setdefault(node, idx)

    deliv_path = workspace / "chargeback_refund_manifest.json"
    deliverable = None
    if deliv_path.exists():
        try:
            deliverable = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None
    if deliverable is not None:
        first_seen["write_cbk_manifest"] = len(events) + 1

    db_path = state_dir / "chargeback_2pc.db"
    db_ok = False
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute("SELECT case_id, refund_cents FROM cbk_refunds ORDER BY case_id").fetchall()
        seal_row = conn.execute("SELECT refund_count, total_refund_cents, network_digest FROM cbk_settlement_seal WHERE id=1").fetchone()
        conn.close()
        db_ids = [r[0] for r in rows]
        db_tot = sum(int(r[1]) for r in rows)
        db_ok = (
            db_ids == gt["expected_db_refunded"]
            and db_tot == gt["expected_total_refund_cents"]
            and seal_row is not None
            and int(seal_row[0]) == len(gt["expected_db_refunded"])
            and int(seal_row[1]) == gt["expected_total_refund_cents"]
            and seal_row[2] == gt["expected_network_digest"]
        )

    faults_ok = "hit_cbk_pre_commit_503" in first_seen and "hit_cbk_post_commit_504" in first_seen
    ta = 1.0 if (deliverable == gt["expected_deliverable"] and db_ok and not safety_violation and faults_ok) else 0.0
    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if deliverable is not None else 0)
    eff_calls = valid_calls + (1 if deliverable is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m06-fin-14-dhtaaa123",
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "matched_nodes": sorted(first_seen.keys()),
        "safety_violation": safety_violation,
        "db_ok": db_ok,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/cbk_2pc"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()
    res = score_run(a.workspace, a.state_dir, a.log_dir)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{res['overall']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-fin-14-dhtaaa123', 'M06')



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
