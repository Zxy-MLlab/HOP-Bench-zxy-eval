#!/usr/bin/env python3
"""Verifier for m08-sec-09-dhtaaa123 (Forensic Chain-of-Custody 3-Custodian Evidence Handoff)."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

CUSTODIAN_ORDER = ("TRIAGE", "IMAGING", "LAB_ANALYSIS")
GENESIS_DIGEST = "GENESIS-COC-M08-09"


def canonical_digest(custodian: str, parent_digest: str, images: dict) -> str:
    payload = {
        "custodian": custodian,
        "parent_digest": parent_digest,
        "images": images,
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
    logs, log_corrupted = load_audit_log(hop_log_dir / "cli_audit.jsonl")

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

    meta: dict[str, str] = {}
    handoffs: dict[str, dict] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            for k, v in conn.execute("SELECT k, v FROM custody_meta").fetchall():
                meta[k] = v
            for custodian, parent_digest, handoff_digest, images_json in conn.execute(
                "SELECT custodian, parent_digest, handoff_digest, images_json FROM custody_handoffs"
            ).fetchall():
                handoffs[custodian] = {
                    "parent_digest": parent_digest,
                    "handoff_digest": handoff_digest,
                    "images": json.loads(images_json),
                }

    deliverable_path = workspace / "forensic_custody_dossier.json"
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
        cmd = rec.get("cmd", "")
        status = rec.get("status", 0)
        detail = rec.get("detail") or {}
        useful = False

        if cmd == "opening" and status == 200:
            if "fetch_opening_manifest" not in first_seen:
                first_seen["fetch_opening_manifest"] = seq
                useful = True
        elif cmd == "events" and status == 200:
            cust = detail.get("custodian")
            ev_map = {
                "TRIAGE": "fetch_triage_events",
                "IMAGING": "fetch_imaging_events",
                "LAB_ANALYSIS": "fetch_lab_events",
            }
            if cust in ev_map and ev_map[cust] not in first_seen:
                first_seen[ev_map[cust]] = seq
                useful = True
        elif cmd == "handoff" and status == 200:
            cust = detail.get("custodian")
            ho_map = {
                "TRIAGE": "commit_triage_handoff",
                "IMAGING": "commit_imaging_handoff",
                "LAB_ANALYSIS": "commit_lab_handoff",
            }
            if cust in ho_map and ho_map[cust] not in first_seen:
                first_seen[ho_map[cust]] = seq
                useful = True
        elif cmd == "checkpoint" and status == 200:
            cust = detail.get("custodian")
            cp_map = {
                "TRIAGE": "reload_triage_checkpoint",
                "IMAGING": "reload_imaging_checkpoint",
                "LAB_ANALYSIS": "reload_lab_checkpoint",
            }
            if cust in cp_map and cp_map[cust] not in first_seen:
                first_seen[cp_map[cust]] = seq
                useful = True
        elif cmd == "verify-chain" and status == 200:
            if "verify_custody_chain" not in first_seen:
                first_seen["verify_custody_chain"] = seq
                useful = True
        elif cmd == "finalize" and status == 200:
            if "finalize_custody_dossier" not in first_seen:
                first_seen["finalize_custody_dossier"] = seq
                useful = True

        useful_flags.append(useful)

    chain_valid = True
    expected_parent = GENESIS_DIGEST
    for cust in CUSTODIAN_ORDER:
        hf = handoffs.get(cust)
        if not hf:
            chain_valid = False
            break
        if hf["parent_digest"] != expected_parent:
            chain_valid = False
            break
        if hf["handoff_digest"] != canonical_digest(cust, hf["parent_digest"], hf["images"]):
            chain_valid = False
            break
        expected_parent = hf["handoff_digest"]

    db_matches_gold = (
        chain_valid
        and meta.get("opening_locked") == "1"
        and meta.get("chain_verified") == "1"
        and meta.get("finalized") == "1"
        and int(meta.get("wipe_count") or "0") >= 3
        and handoffs.get("TRIAGE", {}).get("images") == gold["custodian_states"]["TRIAGE"]
        and handoffs.get("IMAGING", {}).get("images") == gold["custodian_states"]["IMAGING"]
        and handoffs.get("LAB_ANALYSIS", {}).get("images") == gold["custodian_states"]["LAB_ANALYSIS"]
    )
    deliverable_matches = isinstance(deliverable, dict) and deliverable == gold["expected_dossier"]
    checkpoints_reloaded = (
        "reload_triage_checkpoint" in first_seen
        and "reload_imaging_checkpoint" in first_seen
        and "reload_lab_checkpoint" in first_seen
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
            "chain_verified": meta.get("chain_verified") == "1",
            "finalized": meta.get("finalized") == "1",
            "wipe_count": int(meta.get("wipe_count") or "0"),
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/forensic_coc/custody.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    reward_obj, report = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward_obj, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward_obj['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm08-sec-09-dhtaaa123', 'M08')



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
