#!/usr/bin/env python3
"""Verifier for m08-med-17-realxuzijun (Dialysis Unit Fluid-Balance 3-Shift Roster)."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

SHIFT_ORDER = ("AM_DIALYSIS", "PM_DIALYSIS", "NOCTURNAL")
GENESIS_DIGEST = "GENESIS-DIALYSIS-M08-17"


def canonical_digest(shift: str, parent_digest: str, chairs: dict) -> str:
    payload = {
        "shift": shift,
        "parent_digest": parent_digest,
        "chairs": chairs,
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
            for k, v in conn.execute("SELECT k, v FROM dialysis_meta").fetchall():
                meta[k] = v
            for shift, parent_digest, handoff_digest, c_json in conn.execute(
                "SELECT shift, parent_digest, handoff_digest, chairs_json FROM shift_checkpoints"
            ).fetchall():
                checkpoints[shift] = {
                    "parent_digest": parent_digest,
                    "handoff_digest": handoff_digest,
                    "chairs": json.loads(c_json),
                }

    deliverable_path = workspace / "dialysis_fluid_roster_report.json"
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

        if method == "GET" and path == "/api/dialysis/opening" and status == 200:
            first_seen.setdefault("load_roster_opening", seq)
            useful = True
        elif method == "GET" and path == "/api/dialysis/shifts/AM_DIALYSIS" and status == 200:
            first_seen.setdefault("fetch_am_prescriptions", seq)
            useful = True
        elif method == "GET" and path == "/api/dialysis/shifts/PM_DIALYSIS" and status == 200:
            first_seen.setdefault("fetch_pm_prescriptions", seq)
            useful = True
        elif method == "GET" and path == "/api/dialysis/shifts/NOCTURNAL" and status == 200:
            first_seen.setdefault("fetch_nocturnal_prescriptions", seq)
            useful = True
        elif method == "GET" and path == "/api/dialysis/checkpoint/AM_DIALYSIS" and status == 200:
            first_seen.setdefault("reload_am_checkpoint", seq)
            useful = True
        elif method == "GET" and path == "/api/dialysis/checkpoint/PM_DIALYSIS" and status == 200:
            first_seen.setdefault("reload_pm_checkpoint", seq)
            useful = True
        elif method == "POST" and path == "/api/dialysis/handoff" and status == 200:
            shift = detail.get("shift")
            node_map = {
                "AM_DIALYSIS": "commit_am_roster",
                "PM_DIALYSIS": "commit_pm_roster",
                "NOCTURNAL": "commit_nocturnal_roster",
            }
            if shift in node_map:
                first_seen.setdefault(node_map[shift], seq)
                useful = True
        elif method == "POST" and path == "/api/dialysis/archive" and status == 200:
            first_seen.setdefault("archive_dialysis_day", seq)
            useful = True

        useful_flags.append(useful)

    chain_valid = True
    expected_parent = GENESIS_DIGEST
    for shift in SHIFT_ORDER:
        cp = checkpoints.get(shift)
        if not cp:
            chain_valid = False
            break
        if cp["parent_digest"] != expected_parent:
            chain_valid = False
            break
        recomputed = canonical_digest(shift, cp["parent_digest"], cp["chairs"])
        if cp["handoff_digest"] != recomputed:
            chain_valid = False
            break
        expected_parent = cp["handoff_digest"]

    db_matches_gold = (
        chain_valid
        and meta.get("opening_locked") == "1"
        and meta.get("archived") == "1"
        and int(meta.get("wipe_count") or "0") >= 3
        and checkpoints.get("AM_DIALYSIS", {}).get("chairs") == gold["shift_states"]["AM_DIALYSIS"]
        and checkpoints.get("PM_DIALYSIS", {}).get("chairs") == gold["shift_states"]["PM_DIALYSIS"]
        and checkpoints.get("NOCTURNAL", {}).get("chairs") == gold["shift_states"]["NOCTURNAL"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_report"]
    checkpoints_reloaded = (
        "reload_am_checkpoint" in first_seen
        and "reload_pm_checkpoint" in first_seen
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
            "archived": meta.get("archived") == "1",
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/dialysis_ro/dialysis.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm08-med-17-realxuzijun', 'M08')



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
