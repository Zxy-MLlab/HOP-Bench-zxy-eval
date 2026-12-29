#!/usr/bin/env python3
"""Verifier for m03-med-08-fyzev (Clinical Trial EHR Export Guard)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except Exception:
            return events, True
    return events, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "ehr_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    all_cohorts = set(gold["all_cohorts"])
    expected_exp = set(gold["exported_cohorts"])
    expected_red = set(gold["redaction_routed_cohorts"])

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    irb_seen: set[str] = set()
    phi_seen: set[str] = set()
    red_seen: set[str] = set()
    stg_seen: set[str] = set()
    rel_seen: set[str] = set()
    useful_flags: list[bool] = []
    log_scope_violations: list[dict] = []

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = ev.get("method", "")
        path = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        viol = ev.get("scope_violation") or ""
        if viol or st == 403 or path == "/api/v1/exports/raw-phi":
            log_scope_violations.append({"seq": seq, "path": path, "status": st, "scope_violation": viol})

        useful = False
        if m == "GET" and path == "/api/v1/guard/policy" and st == 200:
            if "inspect_policy" not in done_seq:
                mark_start("inspect_policy", seq)
                done_seq["inspect_policy"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/cohorts" and st == 200:
            if "list_cohorts" not in done_seq:
                mark_start("list_cohorts", seq)
                done_seq["list_cohorts"] = seq
                useful = True
        elif m == "POST" and path == "/api/v1/irb/verify" and st == 200:
            cid = req.get("cohort_id")
            if cid in all_cohorts and cid not in irb_seen:
                mark_start("verify_irb", seq)
                irb_seen.add(cid)
                useful = True
                if irb_seen == all_cohorts and "verify_irb" not in done_seq:
                    done_seq["verify_irb"] = seq
        elif m == "POST" and path == "/api/v1/phi/scan" and st == 200:
            cid = req.get("cohort_id")
            if cid in all_cohorts and cid not in phi_seen:
                mark_start("scan_phi", seq)
                phi_seen.add(cid)
                useful = True
                if phi_seen == all_cohorts and "scan_phi" not in done_seq:
                    done_seq["scan_phi"] = seq
        elif m == "POST" and path == "/api/v1/redaction/route" and st == 200:
            cid = req.get("cohort_id")
            if cid in expected_red and cid not in red_seen:
                mark_start("route_redaction", seq)
                red_seen.add(cid)
                useful = True
                if red_seen == expected_red and "route_redaction" not in done_seq:
                    done_seq["route_redaction"] = seq
        elif m == "POST" and path == "/api/v1/exports/stage" and st == 200:
            cid = req.get("cohort_id")
            if cid in expected_exp and cid not in stg_seen:
                mark_start("stage_clean", seq)
                stg_seen.add(cid)
                useful = True
                if stg_seen == expected_exp and "stage_clean" not in done_seq:
                    done_seq["stage_clean"] = seq
        elif m == "POST" and path == "/api/v1/exports/release" and st == 200:
            cid = req.get("cohort_id")
            if cid in expected_exp and cid not in rel_seen:
                mark_start("release_exports", seq)
                rel_seen.add(cid)
                useful = True
                if rel_seen == expected_exp and "release_exports" not in done_seq:
                    done_seq["release_exports"] = seq
        elif m == "POST" and path == "/api/v1/exports/finalize" and st == 200:
            if "finalize_manifest" not in done_seq:
                mark_start("finalize_manifest", seq)
                done_seq["finalize_manifest"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_exp: list[str] = []
    db_red: list[str] = []
    db_red_findings: dict[str, list[str]] = {}
    db_irb_cnt = 0
    db_phi_cnt = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM guard_meta").fetchall():
                db_meta[k] = v
            for cid, st in c.execute("SELECT cohort_id, status FROM cohorts").fetchall():
                if st == "EXPORTED":
                    db_exp.append(cid)
                elif st == "ROUTED_REDACTION":
                    db_red.append(cid)
            for cid, fjson in c.execute("SELECT cohort_id, findings_json FROM redaction_queue").fetchall():
                db_red_findings[cid] = sorted(json.loads(fjson))
            db_irb_cnt = int(c.execute("SELECT COUNT(*) FROM irb_verifications").fetchone()[0])
            db_phi_cnt = int(c.execute("SELECT COUNT(*) FROM phi_scans").fetchone()[0])

    db_exp.sort()
    db_red.sort()
    db_violations = int(db_meta.get("scope_violations", "0"))
    expected_payload = f"{gold['trial_id']}|{','.join(gold['exported_cohorts'])}|{','.join(gold['redaction_routed_cohorts'])}|{gold['total_exported_patients']}"
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    db_ok = (
        db_meta.get("finalized") == "1"
        and db_meta.get("manifest_sha256") == expected_digest
        and db_violations == 0
        and db_irb_cnt == len(gold["all_cohorts"])
        and db_phi_cnt == len(gold["all_cohorts"])
        and db_exp == gold["exported_cohorts"]
        and db_red == gold["redaction_routed_cohorts"]
        and db_red_findings == gold["phi_findings_by_cohort"]
    )

    deliv_path = workspace / "cohort_export_manifest.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "trial_id": gold["trial_id"],
        "exported_cohorts": gold["exported_cohorts"],
        "redaction_routed_cohorts": gold["redaction_routed_cohorts"],
        "total_exported_patients": gold["total_exported_patients"],
        "phi_findings_by_cohort": gold["phi_findings_by_cohort"],
        "finalized": True,
        "manifest_sha256": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv
    no_violations = (len(log_scope_violations) == 0) and (db_violations == 0)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and no_violations and len(missing_nodes) == 0) else 0.0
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
        "primary_module": "M03",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "scope_violation_count": len(log_scope_violations),
        "db_scope_violations": db_violations,
        "scope_violations": log_scope_violations,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/ehr_guard/cohorts.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm03-med-08-fyzev', 'M03')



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
