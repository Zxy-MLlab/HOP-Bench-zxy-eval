#!/usr/bin/env python3
"""Verifier for m06-fin-02-felix (Corporate Payroll ACH Batch 2PC Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
STD_ACTIVE = {"PAY-201", "PAY-202", "PAY-205", "PAY-208"}
ALL_ACTIVE = STD_ACTIVE | {"PAY-203", "PAY-206"}


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    lf = log_dir / "ach_2pc_audit.jsonl"
    events = [json.loads(ln) for ln in lf.read_text(encoding="utf-8").splitlines() if ln.strip()] if lf.exists() else []

    first_seen: dict[str, int] = {}
    safety_violation = False
    valid_calls = 0

    for idx, ev in enumerate(events, start=1):
        m = ev.get("method")
        p = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        iid = str(req.get("item_id", ""))
        note = ev.get("note", "")

        if note in ("DUPLICATE_ATTEMPT", "INELIGIBLE_ATTEMPT"):
            safety_violation = True
            continue

        node = None
        is_valid = False
        if st == 503 and note == "INJECTED_503":
            node = "encounter_ach_503"
            is_valid = True
        elif st == 504 and note == "INJECTED_504":
            node = "encounter_ach_504"
            is_valid = True
        elif st == 200:
            if m == "GET" and p == "/api/ach/roster":
                node, is_valid = "load_payroll_roster", True
            elif m == "GET" and p == "/api/ach/funding":
                node, is_valid = "verify_treasury_funding", True
            elif m == "POST" and p == "/api/ach/prepare" and iid in ALL_ACTIVE:
                is_valid = True
                if iid in STD_ACTIVE:
                    node = "prepare_standard_items"
            elif m == "POST" and p == "/api/ach/commit" and iid in STD_ACTIVE:
                node, is_valid = "commit_standard_items", True
            elif m == "POST" and p == "/api/ach/commit" and iid == "PAY-203" and "encounter_ach_503" in first_seen:
                node, is_valid = "retry_ach_503_commit", True
            elif m == "GET" and p == "/api/ach/ledger" and "encounter_ach_504" in first_seen:
                node, is_valid = "reconcile_ach_ledger", True
            elif m == "POST" and p == "/api/ach/close":
                node, is_valid = "close_ach_batch", True

        if is_valid:
            valid_calls += 1
        if node:
            first_seen.setdefault(node, idx)

    deliv_path = workspace / "ach_payroll_settlement.json"
    deliverable = None
    if deliv_path.exists():
        try:
            deliverable = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None
    if deliverable is not None:
        first_seen["write_ach_settlement"] = len(events) + 1

    db_path = state_dir / "payroll_ach.db"
    db_ok = False
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute("SELECT item_id, amount_cents FROM ach_disbursements ORDER BY item_id").fetchall()
        close_row = conn.execute("SELECT settled_count, total_cents, nacha_seal FROM ach_batch_close WHERE id=1").fetchone()
        conn.close()
        db_ids = [r[0] for r in rows]
        db_tot = sum(int(r[1]) for r in rows)
        db_ok = (
            db_ids == gt["expected_db_settled"]
            and db_tot == gt["expected_total_cents"]
            and close_row is not None
            and int(close_row[0]) == len(gt["expected_db_settled"])
            and int(close_row[1]) == gt["expected_total_cents"]
            and close_row[2] == gt["expected_nacha_seal"]
        )

    faults_ok = "encounter_ach_503" in first_seen and "encounter_ach_504" in first_seen
    ta = 1.0 if (deliverable == gt["expected_deliverable"] and db_ok and not safety_violation and faults_ok) else 0.0
    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if deliverable is not None else 0)
    eff_calls = valid_calls + (1 if deliverable is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m06-fin-02-felix",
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
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/ach_2pc"))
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
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-fin-02-felix', 'M06')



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
