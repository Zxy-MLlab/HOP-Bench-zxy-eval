#!/usr/bin/env python3
"""Verifier for m07-sec-15-wrqgh (SIEM Detection Rule Deployment & Replay Verification Gate)."""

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
    rules: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM siem_meta").fetchall():
                meta[k] = v
            for rid, ver, fired, exp, stg, pat, pid in conn.execute(
                """
                SELECT rule_id, deployed_version, alerts_fired, expected_alerts, staged, patched, patch_id
                FROM detection_rule_state
                """
            ).fetchall():
                rules[rid] = {
                    "deployed_version": ver,
                    "alerts_fired": int(fired),
                    "expected_alerts": int(exp),
                    "staged": bool(stg),
                    "patched": bool(pat),
                    "patch_id": pid,
                }

    deliverable_path = workspace / "siem_release_seal.json"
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

        if method == "GET" and path == "/siem/v1/policy" and status == 200:
            first_seen.setdefault("get_release_policy", seq)
            useful = True
        elif method == "GET" and path == "/siem/v1/rules" and status == 200:
            first_seen.setdefault("list_detection_rules", seq)
            useful = True
        elif method == "GET" and path == "/siem/v1/replay-corpus" and status == 200:
            first_seen.setdefault("fetch_replay_corpus", seq)
            useful = True
        elif method == "POST" and path == "/siem/v1/lint-pack" and status == 200:
            first_seen.setdefault("lint_rule_pack", seq)
            useful = True
        elif method == "POST" and path == "/siem/v1/stage-bundle" and status == 200:
            first_seen.setdefault("stage_rule_bundle", seq)
            useful = True
        elif method == "POST" and path == "/siem/v1/deploy" and status == 200:
            first_seen.setdefault("deploy_rules_to_engine", seq)
            useful = True
        elif method == "POST" and path == "/siem/v1/replay-run" and status == 200:
            first_seen.setdefault("run_replay_suite", seq)
            useful = True
        elif method == "GET" and path == "/siem/v1/alert-readback" and status == 200:
            astatus = detail.get("alert_status")
            if astatus == "RULE_REPLAY_FAILURE":
                first_seen.setdefault("readback_alerts_initial", seq)
                useful = True
            elif astatus == "ALL_RULES_TRIGGERED":
                first_seen.setdefault("readback_alerts_verified", seq)
                useful = True
        elif method == "GET" and path == f"/siem/v1/rules/{gold['patched_rule_id']}/replay-trace" and status == 200:
            first_seen.setdefault("inspect_failed_rule_trace", seq)
            useful = True
        elif method == "POST" and path == "/siem/v1/patch-rule" and status == 200:
            if detail.get("rule_id") == gold["patched_rule_id"] and detail.get("patch_id") == gold["patch_id"]:
                first_seen.setdefault("patch_failed_rule", seq)
                useful = True
        elif method == "GET" and path == "/siem/v1/release-invariants" and status == 200 and detail.get("passed") is True:
            first_seen.setdefault("check_release_invariants", seq)
            useful = True
        elif method == "POST" and path == "/siem/v1/seal-release" and status == 200:
            first_seen.setdefault("seal_siem_release", seq)
            useful = True

        useful_flags.append(useful)

    counts_db = {rid: row["alerts_fired"] for rid, row in rules.items()}
    all_triggered_db = (
        len(rules) == 8
        and all(
            row["staged"]
            and row["deployed_version"] == gold["ruleset_version"]
            and row["alerts_fired"] == row["expected_alerts"]
            for row in rules.values()
        )
    )
    db_matches_gold = (
        all_triggered_db
        and counts_db == gold["rule_alert_counts"]
        and rules.get(gold["patched_rule_id"], {}).get("patched") is True
        and rules.get(gold["patched_rule_id"], {}).get("patch_id") == gold["patch_id"]
        and meta.get("pack_linted") == "1"
        and meta.get("bundle_staged") == "1"
        and meta.get("rules_deployed") == "1"
        and meta.get("replay_executed") == "1"
        and meta.get("rule_patched") == "1"
        and meta.get("alerts_verified") == "1"
        and meta.get("invariants_passed") == "1"
        and meta.get("release_sealed") == "1"
        and meta.get("release_digest") == gold["release_digest"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_deliverable"]
    replay_gate_verified = (
        "readback_alerts_initial" in first_seen
        and "patch_failed_rule" in first_seen
        and "readback_alerts_verified" in first_seen
        and "check_release_invariants" in first_seen
        and "seal_siem_release" in first_seen
        and first_seen["readback_alerts_initial"]
        < first_seen["patch_failed_rule"]
        < first_seen["readback_alerts_verified"]
        < first_seen["check_release_invariants"]
        < first_seen["seal_siem_release"]
    )

    task_accuracy = 1.0 if (db_matches_gold and deliverable_matches and replay_gate_verified) else 0.0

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
            "replay_gate_verified": replay_gate_verified,
            "all_triggered_db": all_triggered_db,
            "release_sealed": meta.get("release_sealed") == "1",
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/siem_gate/siem_gate.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm07-sec-15-wrqgh', 'M07')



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
