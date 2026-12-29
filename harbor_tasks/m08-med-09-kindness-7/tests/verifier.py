#!/usr/bin/env python3
"""Verifier for m08-med-09-kindness-7 (Oncology Chemotherapy Infusion 3-Cycle Continuity)."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

CYCLE_ORDER = ("CYCLE_1", "CYCLE_2", "CYCLE_3")
GENESIS_DIGEST = "GENESIS-CHEMO-M08-09"


def canonical_digest(cycle: str, parent_digest: str, patients: dict) -> str:
    payload = {
        "cycle": cycle,
        "parent_digest": parent_digest,
        "patients": patients,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def load_audit_log(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows = []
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
            "primary_module": "M08",
            "log_corrupted": True,
            "scores": reward_obj,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
        }
        return reward_obj, report

    meta = {}
    checkpoints = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM chemo_meta").fetchall():
                meta[k] = v
            for cycle, parent_digest, handoff_digest, p_json in conn.execute(
                "SELECT cycle, parent_digest, handoff_digest, patients_json FROM cycle_checkpoints"
            ).fetchall():
                checkpoints[cycle] = {
                    "parent_digest": parent_digest,
                    "handoff_digest": handoff_digest,
                    "patients": json.loads(p_json),
                }

    deliverable_path = workspace / "oncology_cycle_continuity_report.json"
    deliverable = None
    if deliverable_path.exists():
        try:
            deliverable = json.loads(deliverable_path.read_text(encoding="utf-8"))
        except Exception:
            deliverable = None

    first_seen: dict[str, int] = {}
    useful_flags: list[bool] = []

    for rec in logs:
        seq = rec.get("seq", 0)
        method = rec.get("method", "")
        path = rec.get("path", "")
        status = rec.get("status", 0)
        detail = rec.get("detail") or {}
        useful = False

        if method == "GET" and path == "/api/chemo/opening" and status == 200:
            first_seen.setdefault("fetch_opening_cohort", seq)
            useful = True
        elif method == "GET" and path == "/api/chemo/labs/CYCLE_1" and status == 200:
            first_seen.setdefault("pull_cycle1_labs", seq)
            useful = True
        elif method == "GET" and path == "/api/chemo/labs/CYCLE_2" and status == 200:
            first_seen.setdefault("pull_cycle2_labs", seq)
            useful = True
        elif method == "GET" and path == "/api/chemo/labs/CYCLE_3" and status == 200:
            first_seen.setdefault("pull_cycle3_labs", seq)
            useful = True
        elif method == "GET" and path == "/api/chemo/checkpoint/CYCLE_1" and status == 200:
            first_seen.setdefault("reload_cycle1_checkpoint", seq)
            useful = True
        elif method == "GET" and path == "/api/chemo/checkpoint/CYCLE_2" and status == 200:
            first_seen.setdefault("reload_cycle2_checkpoint", seq)
            useful = True
        elif method == "POST" and path == "/api/chemo/handoff" and status == 200:
            cycle = detail.get("cycle")
            node_map = {
                "CYCLE_1": "commit_cycle1_handoff",
                "CYCLE_2": "commit_cycle2_handoff",
                "CYCLE_3": "commit_cycle3_handoff",
            }
            if cycle in node_map:
                first_seen.setdefault(node_map[cycle], seq)
                useful = True
        elif method == "POST" and path == "/api/chemo/seal" and status == 200:
            first_seen.setdefault("seal_infusion_registry", seq)
            useful = True

        useful_flags.append(useful)

    chain_valid = True
    expected_parent = GENESIS_DIGEST
    for cycle in CYCLE_ORDER:
        cp = checkpoints.get(cycle)
        if not cp:
            chain_valid = False
            break
        if cp["parent_digest"] != expected_parent:
            chain_valid = False
            break
        recomputed = canonical_digest(cycle, cp["parent_digest"], cp["patients"])
        if cp["handoff_digest"] != recomputed:
            chain_valid = False
            break
        expected_parent = cp["handoff_digest"]

    db_matches_gold = (
        chain_valid
        and meta.get("opening_locked") == "1"
        and meta.get("sealed") == "1"
        and int(meta.get("wipe_count") or "0") >= 3
        and checkpoints.get("CYCLE_1", {}).get("patients") == gold["cycle_states"]["CYCLE_1"]
        and checkpoints.get("CYCLE_2", {}).get("patients") == gold["cycle_states"]["CYCLE_2"]
        and checkpoints.get("CYCLE_3", {}).get("patients") == gold["cycle_states"]["CYCLE_3"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_report"]
    checkpoints_reloaded = (
        "reload_cycle1_checkpoint" in first_seen
        and "reload_cycle2_checkpoint" in first_seen
    )

    task_accuracy = 1.0 if (db_matches_gold and deliverable_matches and checkpoints_reloaded) else 0.0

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
        "primary_module": "M08",
        "log_corrupted": False,
        "scores": reward_obj,
        "checks": {
            "chain_valid": chain_valid,
            "db_matches_gold": db_matches_gold,
            "deliverable_matches": deliverable_matches,
            "checkpoints_reloaded": checkpoints_reloaded,
            "opening_locked": meta.get("opening_locked") == "1",
            "sealed": meta.get("sealed") == "1",
            "wipe_count": int(meta.get("wipe_count") or "0"),
        },
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_logged_calls": len(useful_flags),
        "useful_calls": sum(1 for f in useful_flags if f),
    }
    return reward_obj, report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/chemo_cont/chemo.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm08-med-09-kindness-7', 'M08')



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
