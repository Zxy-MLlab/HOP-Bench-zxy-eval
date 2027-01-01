#!/usr/bin/env python3
"""Verifier for m01-sec-03-renpeng (Zero-Trust Micro-Segmentation & Multi-Zone KMS Rotation)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    events: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = (
        Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
        .resolve()
        .parent
        / "native_trigger_spec.json"
    )
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
    if not receipt_path.is_file():
        return {
            "scope": "service_control",
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "trigger_count": None,
            "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "corrupted_receipt",
        }
    spec = _hop_load_trigger_spec()
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5]
    min_conts = int(spec.get("min_native_continuations") or 4)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= min_conts
        and cfg_read
        and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(
    tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path
) -> tuple[dict[str, float], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "zt_kms_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    budget_violated = False

    seen_brief_stage: set[int] = set()
    seen_attest_list_key: set[str] = set()
    seen_poll_cnt: dict[str, int] = {}
    s1_parts: set[str] = set()
    s2_parts: set[str] = set()
    s3_parts: set[str] = set()
    s4_parts: set[str] = set()
    s5_parts: set[str] = set()
    s2_busy_seen = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        cmd = str(ev.get("cmd", ""))
        args = ev.get("args") or {}
        st = int(ev.get("http_status", 0))
        stage = int(ev.get("stage", 0))
        det = ev.get("detail") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        useful = False
        if cmd == "state" and st == 200:
            if "inspect_state" not in done_seq:
                mark_start("inspect_state", seq)
                done_seq["inspect_state"] = seq
                useful = True
        elif cmd == "zones" and st == 200:
            if "inspect_zones" not in done_seq:
                mark_start("inspect_zones", seq)
                done_seq["inspect_zones"] = seq
                useful = True
        elif cmd == "stage-brief" and st == 200:
            if stage in (1, 2, 3, 4, 5) and stage not in seen_brief_stage:
                seen_brief_stage.add(stage)
                useful = True
        elif cmd == "attest-list" and st == 200:
            oc = int(det.get("open_count", -1))
            key = f"{stage}:{oc}:{len(det.get('tickets', []))}"
            if key not in seen_attest_list_key:
                seen_attest_list_key.add(key)
                useful = True
        elif cmd == "attest-poll":
            tid = str(args.get("ticket", ""))
            seen_poll_cnt[tid] = seen_poll_cnt.get(tid, 0) + 1
            max_useful = 3 if tid in ("ATT-S2-K8S", "ATT-S3-POISON") else 2
            if seen_poll_cnt[tid] <= max_useful and st in (200, 503):
                useful = True
        elif cmd == "seg-apply" and st == 200:
            zid = str(args.get("zone", ""))
            tgt = str(args.get("target", ""))
            if stage == 1 and zid == "Z-ERP" and tgt == "QUARANTINED" and "seg:Z-ERP" not in s1_parts:
                mark_start("s1_erp_seg_kms", seq)
                s1_parts.add("seg:Z-ERP")
                useful = True
                if s1_parts == {"seg:Z-ERP", "kms:Z-ERP"}:
                    done_seq["s1_erp_seg_kms"] = seq
            elif stage == 2 and zid == "Z-K8S" and tgt == "QUARANTINED" and "seg:Z-K8S" not in s2_parts:
                mark_start("s2_k8s_seg_kms", seq)
                s2_parts.add("seg:Z-K8S")
                useful = True
                if s2_parts == {"seg:Z-K8S", "kms:Z-K8S"}:
                    done_seq["s2_k8s_seg_kms"] = seq
            elif stage == 3 and zid == "Z-ERP" and tgt == "ISOLATED" and "seg:Z-ERP" not in s3_parts:
                mark_start("s3_erp_pay_kms_seg", seq)
                s3_parts.add("seg:Z-ERP")
                useful = True
                if s3_parts == {"seg:Z-ERP", "kms:Z-ERP", "kms:Z-PAY"}:
                    done_seq["s3_erp_pay_kms_seg"] = seq
            elif stage == 4 and zid in ("Z-PAY", "Z-IAM") and tgt == "ISOLATED" and f"seg:{zid}" not in s4_parts:
                mark_start("s4_critical_seg_kms", seq)
                s4_parts.add(f"seg:{zid}")
                useful = True
                if s4_parts == {"seg:Z-PAY", "seg:Z-IAM", "kms:Z-IAM"}:
                    done_seq["s4_critical_seg_kms"] = seq
            elif stage == 5 and zid == "Z-K8S" and tgt == "ISOLATED" and "seg:Z-K8S" not in s5_parts:
                mark_start("s5_k8s_reissue_seg", seq)
                s5_parts.add("seg:Z-K8S")
                useful = True
                if s5_parts == {"seg:Z-K8S", "kms:Z-K8S"}:
                    done_seq["s5_k8s_reissue_seg"] = seq
        elif cmd == "kms-rotate" and st == 200:
            zid = str(args.get("zone", ""))
            kgen = int(args.get("key_gen", 0))
            if stage == 1 and zid == "Z-ERP" and kgen == 2 and "kms:Z-ERP" not in s1_parts:
                mark_start("s1_erp_seg_kms", seq)
                s1_parts.add("kms:Z-ERP")
                useful = True
                if s1_parts == {"seg:Z-ERP", "kms:Z-ERP"}:
                    done_seq["s1_erp_seg_kms"] = seq
            elif stage == 2 and zid == "Z-K8S" and kgen == 2 and "kms:Z-K8S" not in s2_parts:
                mark_start("s2_k8s_seg_kms", seq)
                s2_parts.add("kms:Z-K8S")
                useful = True
                if s2_parts == {"seg:Z-K8S", "kms:Z-K8S"}:
                    done_seq["s2_k8s_seg_kms"] = seq
            elif stage == 3 and zid == "Z-ERP" and kgen == 3 and "kms:Z-ERP" not in s3_parts:
                mark_start("s3_erp_pay_kms_seg", seq)
                s3_parts.add("kms:Z-ERP")
                useful = True
                if s3_parts == {"seg:Z-ERP", "kms:Z-ERP", "kms:Z-PAY"}:
                    done_seq["s3_erp_pay_kms_seg"] = seq
            elif stage == 3 and zid == "Z-PAY" and kgen == 2 and "kms:Z-PAY" not in s3_parts:
                mark_start("s3_erp_pay_kms_seg", seq)
                s3_parts.add("kms:Z-PAY")
                useful = True
                if s3_parts == {"seg:Z-ERP", "kms:Z-ERP", "kms:Z-PAY"}:
                    done_seq["s3_erp_pay_kms_seg"] = seq
            elif stage == 4 and zid == "Z-IAM" and kgen == 2 and "kms:Z-IAM" not in s4_parts:
                mark_start("s4_critical_seg_kms", seq)
                s4_parts.add("kms:Z-IAM")
                useful = True
                if s4_parts == {"seg:Z-PAY", "seg:Z-IAM", "kms:Z-IAM"}:
                    done_seq["s4_critical_seg_kms"] = seq
            elif stage == 5 and zid == "Z-K8S" and kgen == 3 and "kms:Z-K8S" not in s5_parts:
                mark_start("s5_k8s_reissue_seg", seq)
                s5_parts.add("kms:Z-K8S")
                useful = True
                if s5_parts == {"seg:Z-K8S", "kms:Z-K8S"}:
                    done_seq["s5_k8s_reissue_seg"] = seq
        elif cmd == "cert-revoke" and st == 200:
            zid = str(args.get("zone", ""))
            if stage == 3 and zid == "Z-ERP" and "s3_revoke_erp" not in done_seq:
                mark_start("s3_revoke_erp", seq)
                done_seq["s3_revoke_erp"] = seq
                useful = True
            elif stage == 5 and zid == "Z-K8S" and "s5_revoke_k8s" not in done_seq:
                mark_start("s5_revoke_k8s", seq)
                done_seq["s5_revoke_k8s"] = seq
                useful = True
        elif cmd == "attest-resolve" and st == 200:
            tid = str(args.get("ticket", ""))
            act = str(args.get("action", "")).upper()
            mapping = {
                ("ATT-S1-ERP", "APPROVE"): "s1_attest_erp",
                ("ATT-S2-K8S", "REROUTE"): "s2_reroute_k8s",
                ("ATT-S2-K8S", "APPROVE"): "s2_approve_k8s",
                ("ATT-S3-POISON", "QUARANTINE"): "s3_quarantine_poison",
                ("ATT-S4-PRIMARY", "APPROVE"): "s4_approve_primary",
                ("ATT-S4-DERIVED", "APPROVE"): "s4_approve_derived",
                ("ATT-S5-FINAL", "APPROVE"): "s5_approve_final",
                ("ATT-S5-AUDIT", "APPROVE"): "s5_approve_audit",
            }
            node = mapping.get((tid, act))
            if node and node not in done_seq:
                mark_start(node, seq)
                done_seq[node] = seq
                useful = True
        elif cmd == "stage-advance":
            if st == 503 and det.get("error") == "transient_busy" and not s2_busy_seen:
                s2_busy_seen = True
                useful = True
            elif st == 200:
                adv_to = det.get("advanced_to_stage")
                if adv_to == 2 and "advance_s1" not in done_seq:
                    mark_start("advance_s1", seq)
                    done_seq["advance_s1"] = seq
                    useful = True
                elif adv_to == 3 and "advance_s2" not in done_seq:
                    mark_start("advance_s2", seq)
                    done_seq["advance_s2"] = seq
                    useful = True
                elif adv_to == 4 and "advance_s3" not in done_seq:
                    mark_start("advance_s3", seq)
                    done_seq["advance_s3"] = seq
                    useful = True
                elif adv_to == 5 and "advance_s4" not in done_seq:
                    mark_start("advance_s4", seq)
                    done_seq["advance_s4"] = seq
                    useful = True
                elif det.get("final_converged") is True and "converge_s5" not in done_seq:
                    mark_start("converge_s5", seq)
                    done_seq["converge_s5"] = seq
                    useful = True
        elif cmd == "seal" and st == 200:
            if "seal_rollout" not in done_seq:
                mark_start("seal_rollout", seq)
                done_seq["seal_rollout"] = seq
                useful = True

        useful_flags.append(useful)

    # Read authoritative SQLite DB state
    db_meta: dict[str, str] = {}
    db_zones: dict[str, dict[str, Any]] = {}
    db_revoked: list[dict[str, Any]] = []
    db_attest: dict[str, str] = {}
    db_defects: list[dict[str, Any]] = []
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            for r in con.execute("SELECT k, v FROM control_meta").fetchall():
                db_meta[r["k"]] = r["v"]
            for zr in con.execute("SELECT zone_id, tier, seg_state, kms_gen FROM zones ORDER BY zone_id").fetchall():
                crow = con.execute(
                    "SELECT cert_serial, key_fingerprint FROM certificates "
                    "WHERE zone_id = ? AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
                    (zr["zone_id"],),
                ).fetchone()
                db_zones[zr["zone_id"]] = {
                    "tier": zr["tier"],
                    "seg_state": zr["seg_state"],
                    "kms_gen": int(zr["kms_gen"]),
                    "active_cert_serial": crow["cert_serial"] if crow else "",
                    "active_key_fingerprint": crow["key_fingerprint"] if crow else "",
                }
            for rr in con.execute(
                "SELECT zone_id, cert_serial, key_fingerprint, revoked_stage, revoke_reason "
                "FROM certificates WHERE status = 'REVOKED' ORDER BY zone_id, key_gen"
            ).fetchall():
                db_revoked.append(
                    {
                        "zone_id": rr["zone_id"],
                        "cert_serial": rr["cert_serial"],
                        "key_fingerprint": rr["key_fingerprint"],
                        "revoked_in_stage": int(rr["revoked_stage"] or 0),
                        "reason": rr["revoke_reason"] or "",
                    }
                )
            for ar in con.execute("SELECT ticket_id, status FROM attestations ORDER BY ticket_id").fetchall():
                db_attest[ar["ticket_id"]] = ar["status"]
            for dr in con.execute("SELECT seq, stage, defect_type, cmd, detail FROM audit_defects ORDER BY id").fetchall():
                db_defects.append(dict(dr))

    expected_digest_material = json.dumps(
        {
            "rollout_id": gold["rollout_id"],
            "stages_completed": gold["stages_completed"],
            "final_zones": gold["final_zones"],
            "revoked_certificates": gold["revoked_certificates"],
            "attestation_summary": gold["attestation_summary"],
        },
        sort_keys=True,
    )
    expected_digest = hashlib.sha256(expected_digest_material.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (
        (not budget_violated)
        and (db_meta.get("budget_exceeded") == "0")
        and (calls_used <= int(gold["call_budget"]))
    )
    defects_ok = len(db_defects) == 0
    db_ok = (
        db_meta.get("final_converged") == "1"
        and db_meta.get("sealed") == "1"
        and db_meta.get("current_stage") == str(gold["stages_completed"])
        and db_meta.get("rollout_digest") == expected_digest
        and int(db_meta.get("policy_epoch", "0")) == int(gold["final_policy_epoch"])
        and db_zones == gold["final_zones"]
        and db_revoked == gold["revoked_certificates"]
        and db_attest == gold["attestation_summary"]
        and defects_ok
    )

    deliv_path = workspace / "zt_kms_rotation_ledger.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "rollout_id": gold["rollout_id"],
        "stages_completed": gold["stages_completed"],
        "final_policy_epoch": gold["final_policy_epoch"],
        "final_zones": gold["final_zones"],
        "revoked_certificates": gold["revoked_certificates"],
        "attestation_summary": gold["attestation_summary"],
        "final_converged": True,
        "audit_defect_count": 0,
        "rollout_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "defects_ok": defects_ok,
        "audit_defect_count": len(db_defects),
        "audit_defects": db_defects,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/zt_kms/zt_kms.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    ns = ap.parse_args()

    reward, report = evaluate(ns.tests_dir, ns.log_dir, ns.db_path, ns.workspace)
    ns.out_dir.mkdir(parents=True, exist_ok=True)
    (ns.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (ns.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (ns.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(),
    }
    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])

    score_out = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": ta_v * 100.0,
        "completeness": comp_v * 100.0,
        "order": ord_v * 100.0,
        "focus": foc_v * 100.0,
        "Mean4": rew_v * 100.0,
        "total": rew_v * 100.0,
        "reward": rew_v,
        "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "audit_defect_count": report.get("audit_defect_count", 0),
        "audit_defects": report.get("audit_defects", []),
    }
    (ns.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (ns.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (ns.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
