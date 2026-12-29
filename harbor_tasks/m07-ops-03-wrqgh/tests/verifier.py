#!/usr/bin/env python3
"""Verifier for m07-ops-03-wrqgh (CDN Edge TLS Certificate Rollout & Probe Verification Gate)."""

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
    pops: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM rollout_meta").fetchall():
                meta[k] = v
            for pid, ser, ocsp, stg, rep, tid in conn.execute(
                """
                SELECT pop_id, served_serial, ocsp_staple_id, staged, repushed, ticket_id
                FROM pop_tls_state
                """
            ).fetchall():
                pops[pid] = {
                    "served_serial": ser,
                    "ocsp_staple_id": ocsp,
                    "staged": bool(stg),
                    "repushed": bool(rep),
                    "ticket_id": tid,
                }

    deliverable_path = workspace / "cdn_tls_rollout_seal.json"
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

        if method == "GET" and path == "/v1/spec" and status == 200:
            first_seen.setdefault("fetch_rollout_spec", seq)
            useful = True
        elif method == "GET" and path == "/v1/pops" and status == 200:
            first_seen.setdefault("list_edge_pops", seq)
            useful = True
        elif method == "GET" and path == "/v1/bundle" and status == 200:
            first_seen.setdefault("fetch_cert_bundle", seq)
            useful = True
        elif method == "POST" and path == "/v1/verify-bundle" and status == 200:
            first_seen.setdefault("verify_chain_bundle", seq)
            useful = True
        elif method == "POST" and path == "/v1/stage" and status == 200:
            first_seen.setdefault("stage_rollout_manifest", seq)
            useful = True
        elif method == "POST" and path == "/v1/deploy" and status == 200:
            first_seen.setdefault("deploy_tls_chain", seq)
            useful = True
        elif method == "GET" and path == "/v1/probe-readback" and status == 200:
            pstatus = detail.get("probe_status")
            if pstatus == "STALE_POP_DETECTED":
                first_seen.setdefault("probe_readback_initial", seq)
                useful = True
            elif pstatus == "ALL_POPS_CURRENT":
                first_seen.setdefault("probe_readback_verified", seq)
                useful = True
        elif method == "GET" and path == f"/v1/pops/{gold['repushed_pop']}/diag" and status == 200:
            first_seen.setdefault("inspect_stale_pop_diag", seq)
            useful = True
        elif method == "POST" and path == "/v1/repush" and status == 200:
            if detail.get("pop_id") == gold["repushed_pop"] and detail.get("ticket_id") == gold["ticket_id"]:
                first_seen.setdefault("repush_stale_pop", seq)
                useful = True
        elif method == "GET" and path == "/v1/preseal-audit" and status == 200 and detail.get("passed") is True:
            first_seen.setdefault("run_preseal_audit", seq)
            useful = True
        elif method == "POST" and path == "/v1/finalize" and status == 200:
            first_seen.setdefault("finalize_rollout_seal", seq)
            useful = True

        useful_flags.append(useful)

    pop_serials_db = {pid: row["served_serial"] for pid, row in pops.items()}
    all_current_db = (
        len(pops) == 8
        and all(
            row["staged"]
            and row["served_serial"] == gold["cert_serial"]
            and row["ocsp_staple_id"] == gold["ocsp_staple_id"]
            for row in pops.values()
        )
    )
    db_matches_gold = (
        all_current_db
        and pop_serials_db == gold["pop_serials"]
        and pops.get(gold["repushed_pop"], {}).get("repushed") is True
        and pops.get(gold["repushed_pop"], {}).get("ticket_id") == gold["ticket_id"]
        and meta.get("bundle_verified") == "1"
        and meta.get("manifest_staged") == "1"
        and meta.get("deployed") == "1"
        and meta.get("repushed") == "1"
        and meta.get("probe_verified") == "1"
        and meta.get("preseal_audit_passed") == "1"
        and meta.get("finalized") == "1"
        and meta.get("rollout_digest") == gold["rollout_digest"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_deliverable"]
    probe_gate_verified = (
        "probe_readback_initial" in first_seen
        and "repush_stale_pop" in first_seen
        and "probe_readback_verified" in first_seen
        and "run_preseal_audit" in first_seen
        and "finalize_rollout_seal" in first_seen
        and first_seen["probe_readback_initial"] < first_seen["repush_stale_pop"] < first_seen["probe_readback_verified"] < first_seen["run_preseal_audit"] < first_seen["finalize_rollout_seal"]
    )

    task_accuracy = 1.0 if (db_matches_gold and deliverable_matches and probe_gate_verified) else 0.0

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
            "probe_gate_verified": probe_gate_verified,
            "all_current_db": all_current_db,
            "finalized": meta.get("finalized") == "1",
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/cdn_tls/cdn_tls.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-ops-03-wrqgh', 'M07')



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
