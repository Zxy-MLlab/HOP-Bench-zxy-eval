#!/usr/bin/env python3
"""Verifier for m07-sec-17-kindness-7 (Privileged Access Review Certification & Revocation Readback)."""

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
    roles: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM pam_meta").fetchall():
                meta[k] = v
            for rid, init_g, rem_g, ling, bat, term, code in conn.execute(
                """
                SELECT role_id, initial_stale_grants, remaining_stale_grants, lingering_sessions,
                       batched, session_terminated, kill_auth_code
                FROM role_cert_state
                """
            ).fetchall():
                roles[rid] = {
                    "initial_stale_grants": int(init_g),
                    "remaining_stale_grants": int(rem_g),
                    "lingering_sessions": int(ling),
                    "batched": bool(bat),
                    "session_terminated": bool(term),
                    "kill_auth_code": code,
                }

    deliverable_path = workspace / "pam_access_certification.json"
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

        if method == "GET" and path == "/pam/v1/brief" and status == 200:
            first_seen.setdefault("fetch_campaign_brief", seq)
            useful = True
        elif method == "GET" and path == "/pam/v1/roles" and status == 200:
            first_seen.setdefault("list_privileged_roles", seq)
            useful = True
        elif method == "GET" and path == "/pam/v1/stale-grants" and status == 200:
            first_seen.setdefault("fetch_stale_grant_roster", seq)
            useful = True
        elif method == "POST" and path == "/pam/v1/verify-snapshot" and status == 200:
            first_seen.setdefault("verify_directory_snapshot", seq)
            useful = True
        elif method == "POST" and path == "/pam/v1/build-batch" and status == 200:
            first_seen.setdefault("build_revocation_batch", seq)
            useful = True
        elif method == "POST" and path == "/pam/v1/revoke" and status == 200:
            first_seen.setdefault("execute_stale_revocations", seq)
            useful = True
        elif method == "GET" and path == "/pam/v1/directory-readback" and status == 200:
            dstatus = detail.get("directory_status")
            if dstatus == "LINGERING_SESSION_FOUND":
                first_seen.setdefault("readback_directory_initial", seq)
                useful = True
            elif dstatus == "DIRECTORY_CLEAN":
                first_seen.setdefault("readback_directory_clean", seq)
                useful = True
        elif method == "GET" and path == f"/pam/v1/roles/{gold['cleared_role_id']}/sessions" and status == 200:
            first_seen.setdefault("inspect_lingering_session", seq)
            useful = True
        elif method == "POST" and path == "/pam/v1/terminate-session" and status == 200:
            if (
                detail.get("role_id") == gold["cleared_role_id"]
                and detail.get("session_id") == gold["terminated_session_id"]
                and detail.get("kill_auth_code") == gold["kill_auth_code"]
            ):
                first_seen.setdefault("terminate_lingering_session", seq)
                useful = True
        elif method == "POST" and path == "/pam/v1/verify-tokens" and status == 200:
            first_seen.setdefault("verify_token_invalidation", seq)
            useful = True
        elif method == "POST" and path == "/pam/v1/attest-owners" and status == 200:
            first_seen.setdefault("attest_role_owners", seq)
            useful = True
        elif method == "GET" and path == "/pam/v1/cert-gate" and status == 200 and detail.get("passed") is True:
            first_seen.setdefault("run_certification_gate", seq)
            useful = True
        elif method == "POST" and path == "/pam/v1/seal" and status == 200:
            first_seen.setdefault("seal_access_certification", seq)
            useful = True

        useful_flags.append(useful)

    revoked_counts_db = {rid: row["initial_stale_grants"] for rid, row in roles.items()}
    all_clean_db = (
        len(roles) == 8
        and all(
            row["batched"] and row["remaining_stale_grants"] == 0 and row["lingering_sessions"] == 0
            for row in roles.values()
        )
    )
    db_matches_gold = (
        all_clean_db
        and revoked_counts_db == gold["role_revoked_counts"]
        and roles.get(gold["cleared_role_id"], {}).get("session_terminated") is True
        and roles.get(gold["cleared_role_id"], {}).get("kill_auth_code") == gold["kill_auth_code"]
        and meta.get("snapshot_verified") == "1"
        and meta.get("batch_built") == "1"
        and meta.get("revoked") == "1"
        and meta.get("session_terminated") == "1"
        and meta.get("directory_clean_verified") == "1"
        and meta.get("tokens_invalidated") == "1"
        and meta.get("owners_attested") == "1"
        and meta.get("cert_gate_passed") == "1"
        and meta.get("certified") == "1"
        and meta.get("cert_digest") == gold["cert_digest"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_deliverable"]
    cert_gate_verified = (
        "readback_directory_initial" in first_seen
        and "terminate_lingering_session" in first_seen
        and "readback_directory_clean" in first_seen
        and "verify_token_invalidation" in first_seen
        and "attest_role_owners" in first_seen
        and "run_certification_gate" in first_seen
        and "seal_access_certification" in first_seen
        and first_seen["readback_directory_initial"]
        < first_seen["terminate_lingering_session"]
        < first_seen["readback_directory_clean"]
        < first_seen["verify_token_invalidation"]
        < first_seen["attest_role_owners"]
        < first_seen["run_certification_gate"]
        < first_seen["seal_access_certification"]
    )

    task_accuracy = 1.0 if (db_matches_gold and deliverable_matches and cert_gate_verified) else 0.0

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
            "cert_gate_verified": cert_gate_verified,
            "all_clean_db": all_clean_db,
            "certified": meta.get("certified") == "1",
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/pam_cert/pam_cert.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-sec-17-kindness-7', 'M07')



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
