#!/usr/bin/env python3
"""Verifier for m07-med-11-lh (Hospital Formulary Narcotic Vault Closeout Verification)."""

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
    audits: dict[str, dict] = {}
    submissions: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM vault_meta").fetchall():
                meta[k] = v
            for sid, exp, phys, pend, var in conn.execute(
                "SELECT station_id, expected_closing, physical_count, pending_waste, variance FROM station_audits"
            ).fetchall():
                audits[sid] = {
                    "expected_closing": int(exp),
                    "physical_count": int(phys),
                    "pending_waste": int(pend),
                    "variance": int(var),
                }
            for sid, sub, auth, am, did in conn.execute(
                "SELECT station_id, submitted_count, authoritative_count, amended, delta_id FROM batch_submissions"
            ).fetchall():
                submissions[sid] = {
                    "submitted_count": int(sub),
                    "authoritative_count": int(auth),
                    "amended": bool(am),
                    "delta_id": did,
                }

    deliverable_path = workspace / "narcotic_vault_closeout_certificate.json"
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

        if method == "GET" and path == "/policy" and status == 200:
            first_seen.setdefault("fetch_policy", seq)
            useful = True
        elif method == "GET" and path == "/stations" and status == 200:
            first_seen.setdefault("list_stations", seq)
            useful = True
        elif method == "GET" and path == "/witness-logs" and status == 200:
            first_seen.setdefault("fetch_witness_logs", seq)
            useful = True
        elif method == "POST" and path == "/audit-discrepancies" and status == 200:
            first_seen.setdefault("audit_discrepancies", seq)
            useful = True
        elif method == "POST" and path == "/submit-batch" and status == 200:
            first_seen.setdefault("submit_closeout_batch", seq)
            useful = True
        elif method == "GET" and path == "/witness-readback" and status == 200:
            rb_status = detail.get("readback_status")
            if rb_status == "MISMATCH":
                first_seen.setdefault("witness_readback_initial", seq)
                useful = True
            elif rb_status == "MATCHED":
                first_seen.setdefault("witness_readback_verified", seq)
                useful = True
        elif method == "GET" and path == "/adc-delta" and status == 200:
            if detail.get("station_id") == gold["amended_station"]:
                first_seen.setdefault("inspect_adc_delta", seq)
                useful = True
        elif method == "POST" and path == "/amend-station" and status == 200:
            if detail.get("station_id") == gold["amended_station"] and detail.get("delta_id") == gold["delta_id"]:
                first_seen.setdefault("amend_station_count", seq)
                useful = True
        elif method == "GET" and path == "/preseal-check" and status == 200 and detail.get("passed") is True:
            first_seen.setdefault("run_preseal_check", seq)
            useful = True
        elif method == "POST" and path == "/seal" and status == 200:
            first_seen.setdefault("seal_narcotic_vault", seq)
            useful = True

        useful_flags.append(useful)

    final_counts_db = {sid: row["submitted_count"] for sid, row in submissions.items()}
    all_matched_db = (
        len(submissions) == 8
        and all(row["submitted_count"] == row["authoritative_count"] for row in submissions.values())
    )
    db_matches_gold = (
        len(audits) == 8
        and all(a["variance"] == 0 for a in audits.values())
        and all_matched_db
        and final_counts_db == gold["final_counts"]
        and submissions.get(gold["amended_station"], {}).get("amended") is True
        and submissions.get(gold["amended_station"], {}).get("delta_id") == gold["delta_id"]
        and meta.get("audit_completed") == "1"
        and meta.get("batch_submitted") == "1"
        and meta.get("amended") == "1"
        and meta.get("readback_after_amend") == "1"
        and meta.get("preseal_passed") == "1"
        and meta.get("sealed") == "1"
        and meta.get("seal_digest") == gold["seal_digest"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_deliverable"]
    readback_gate_verified = (
        "witness_readback_initial" in first_seen
        and "amend_station_count" in first_seen
        and "witness_readback_verified" in first_seen
        and "run_preseal_check" in first_seen
        and "seal_narcotic_vault" in first_seen
        and first_seen["witness_readback_initial"] < first_seen["amend_station_count"] < first_seen["witness_readback_verified"] < first_seen["run_preseal_check"] < first_seen["seal_narcotic_vault"]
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
            "all_matched_db": all_matched_db,
            "sealed": meta.get("sealed") == "1",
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/vault_close/vault.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-med-11-lh', 'M07')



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
