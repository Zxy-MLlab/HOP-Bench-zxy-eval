#!/usr/bin/env python3
"""Verifier for m01-med-02 (Region-4 Multi-Lab Clinical Organ Match & Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    rows: list[dict] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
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


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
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

    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True
    )
    req_turns = rc.get("required_turns") or [1, 2, 3, 4]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
    in_time = bool(
        conts >= 3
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "clinical_audit.jsonl")

    if corrupted:
        reward = {
            "reward": 0.0,
            "task_accuracy": 0.0,
            "completeness": 0.0,
            "order": 0.0,
            "focus": 0.0,
        }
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

    seen_rules = False
    seen_match_info_rounds: set[int] = set()
    seen_declines_rounds: set[int] = set()
    seen_labs_list = False
    seen_lab_cursors: set[tuple[str, int]] = set()

    # Core stage progress trackers
    r1_dec: set[str] = set()
    r1_cas: set[str] = set()
    r2_rev = False
    r2_dec: set[str] = set()
    r2_cas: set[str] = set()
    r3_rev = False
    r3_cas = False
    r4_dec = False
    r4_cas = False
    verified_seen = False
    r2_busy_seen = False

    # Recheck queue trackers
    seen_recheck_lists: set[tuple[int, int, int]] = set()
    recheck_proc_seen: set[str] = set()
    recheck_ev_cnt: dict[str, int] = {}
    poison_503_cnt = 0
    s1_rerouted = False
    s2_hla_settled = False
    s2_poison_quarantined = False
    s3_tx_checked = False
    s4_final_settled = False
    s4_sub_settled = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        ch = str(ev.get("channel", ""))
        act = str(ev.get("action", ""))
        args = ev.get("args") or {}
        st = int(ev.get("status", 0))
        rnd = int(ev.get("round", 0))
        det = ev.get("detail") or {}
        useful = False

        if ch == "core":
            if act == "rules" and st == 200 and not seen_rules:
                seen_rules = True
                useful = True
            elif act == "match-info" and st == 200:
                if "inspect_match_run" not in done_seq:
                    mark_start("inspect_match_run", seq)
                    done_seq["inspect_match_run"] = seq
                    seen_match_info_rounds.add(rnd)
                    useful = True
                elif rnd not in seen_match_info_rounds:
                    seen_match_info_rounds.add(rnd)
                    useful = True
            elif act == "centers" and st == 200:
                if "list_centers" not in done_seq:
                    mark_start("list_centers", seq)
                    done_seq["list_centers"] = seq
                    useful = True
            elif act == "declines" and st == 200:
                if rnd in (1, 2, 3, 4) and rnd not in seen_declines_rounds:
                    seen_declines_rounds.add(rnd)
                    useful = True
            elif act == "record-decline" and st == 200:
                oid = str(args.get("organ", ""))
                if rnd == 1 and oid in ("ORG-K1", "ORG-L1") and oid not in r1_dec:
                    mark_start("r1_process_declines", seq)
                    r1_dec.add(oid)
                    useful = True
                elif rnd == 2 and oid in ("ORG-L1", "ORG-H1") and oid not in r2_dec:
                    mark_start("r2_revoke_and_cascade", seq)
                    r2_dec.add(oid)
                    useful = True
                elif rnd == 4 and oid == "ORG-U1" and not r4_dec:
                    mark_start("r4_process_decline", seq)
                    r4_dec = True
                    useful = True
            elif act == "revoke-allocation" and st == 200:
                oid = str(args.get("organ", ""))
                if rnd == 2 and oid == "ORG-K1" and not r2_rev:
                    mark_start("r2_revoke_and_cascade", seq)
                    r2_rev = True
                    useful = True
                elif rnd == 3 and oid == "ORG-H1" and not r3_rev:
                    mark_start("r3_revoke_and_reoffer", seq)
                    r3_rev = True
                    useful = True
            elif act == "cascade" and st == 200:
                oid = str(args.get("organ", ""))
                if rnd == 1 and oid in ("ORG-K1", "ORG-L1") and oid not in r1_cas:
                    mark_start("r1_process_declines", seq)
                    r1_cas.add(oid)
                    useful = True
                    if r1_dec == {"ORG-K1", "ORG-L1"} and r1_cas == {"ORG-K1", "ORG-L1"}:
                        done_seq["r1_process_declines"] = seq
                elif rnd == 2 and oid in ("ORG-K1", "ORG-L1", "ORG-H1") and oid not in r2_cas:
                    mark_start("r2_revoke_and_cascade", seq)
                    r2_cas.add(oid)
                    useful = True
                    if r2_rev and r2_dec == {"ORG-L1", "ORG-H1"} and r2_cas == {"ORG-K1", "ORG-L1", "ORG-H1"}:
                        done_seq["r2_revoke_and_cascade"] = seq
                elif rnd == 3 and oid == "ORG-H1" and not r3_cas:
                    mark_start("r3_revoke_and_reoffer", seq)
                    r3_cas = True
                    useful = True
                    if r3_rev:
                        done_seq["r3_revoke_and_reoffer"] = seq
                elif rnd == 4 and oid == "ORG-U1" and not r4_cas:
                    mark_start("r4_process_decline", seq)
                    r4_cas = True
                    useful = True
                    if r4_dec:
                        done_seq["r4_process_decline"] = seq
            elif act == "advance":
                if st == 503 and det.get("error") == "transient_busy" and not r2_busy_seen:
                    r2_busy_seen = True
                    useful = True
                elif st == 200:
                    if det.get("advanced_to_round") == 2 and "advance_r1" not in done_seq:
                        mark_start("advance_r1", seq)
                        done_seq["advance_r1"] = seq
                        useful = True
                    elif det.get("advanced_to_round") == 3 and "advance_r2" not in done_seq:
                        mark_start("advance_r2", seq)
                        done_seq["advance_r2"] = seq
                        useful = True
                    elif det.get("advanced_to_round") == 4 and "advance_r3" not in done_seq:
                        mark_start("advance_r3", seq)
                        done_seq["advance_r3"] = seq
                        useful = True
                    elif det.get("converged") is True and "advance_r4_converge" not in done_seq:
                        mark_start("advance_r4_converge", seq)
                        done_seq["advance_r4_converge"] = seq
                        useful = True
            elif act == "verify-match" and st == 200 and not verified_seen and det.get("ready_to_lock") is True:
                verified_seen = True
                useful = True
            elif act == "lock-allocation" and st == 200 and det.get("converged") is True:
                if "lock_allocation" not in done_seq:
                    mark_start("lock_allocation", seq)
                    done_seq["lock_allocation"] = seq
                    useful = True

        elif ch == "labs":
            if act == "GET /api/clinical/labs" and st == 200 and not seen_labs_list:
                seen_labs_list = True
                useful = True
            elif act.startswith("GET /api/clinical/labs/") and act.endswith("/feed") and st == 200:
                lab_id = act.split("/")[4]
                cur = int(det.get("cursor", -1))
                key = (lab_id, cur)
                if key not in seen_lab_cursors:
                    seen_lab_cursors.add(key)
                    useful = True
                    node = {
                        "LAB-NORTH": "reconcile_lab_north",
                        "LAB-EAST": "reconcile_lab_east",
                        "LAB-WEST": "reconcile_lab_west",
                    }.get(lab_id)
                    if node:
                        mark_start(node, seq)
            elif act == "POST /api/clinical/labs/LAB-WEST/reroute" and st == 200:
                if "reroute_lab_west" not in done_seq:
                    mark_start("reroute_lab_west", seq)
                    done_seq["reroute_lab_west"] = seq
                    useful = True
            elif act.startswith("POST /api/clinical/labs/") and act.endswith("/ack") and st == 200:
                lab_id = act.split("/")[4]
                node = {
                    "LAB-NORTH": "reconcile_lab_north",
                    "LAB-EAST": "reconcile_lab_east",
                    "LAB-WEST": "reconcile_lab_west",
                }.get(lab_id)
                if node and node not in done_seq:
                    mark_start(node, seq)
                    done_seq[node] = seq
                    useful = True

        elif ch == "rechecks":
            if act == "GET /api/clinical/rechecks" and st == 200:
                open_cnt = int(det.get("current_stage_open_count", -1))
                t_cnt = len(det.get("tickets") or [])
                lkey = (rnd, open_cnt, t_cnt)
                if lkey not in seen_recheck_lists:
                    seen_recheck_lists.add(lkey)
                    useful = True
            elif act.startswith("POST /api/clinical/rechecks/") and act.endswith("/process"):
                tid = act.split("/")[4]
                if tid == "RCK-S2-POISON" and st == 503:
                    mark_start("settle_s2_rechecks", seq)
                    poison_503_cnt += 1
                    if poison_503_cnt <= 3:
                        useful = True
                elif tid == "RCK-S3-AMBIG" and st == 504 and tid not in recheck_proc_seen:
                    mark_start("settle_s3_ambig_recheck", seq)
                    recheck_proc_seen.add(tid)
                    useful = True
                elif st == 200 and tid not in recheck_proc_seen:
                    recheck_proc_seen.add(tid)
                    useful = True
                    node = {
                        "RCK-S1-SERUM": "settle_s1_recheck",
                        "RCK-S2-HLA": "settle_s2_rechecks",
                        "RCK-S4-FINAL": "settle_s4_rechecks_and_child",
                        "RCK-S4-SUB": "settle_s4_rechecks_and_child",
                    }.get(tid)
                    if node:
                        mark_start(node, seq)
            elif act == "GET /api/clinical/rechecks/RCK-S3-AMBIG/tx_status" and st == 200 and not s3_tx_checked:
                mark_start("settle_s3_ambig_recheck", seq)
                s3_tx_checked = True
                useful = True
            elif act == "POST /api/clinical/rechecks/RCK-S1-SERUM/reroute" and st == 200 and not s1_rerouted:
                mark_start("settle_s1_recheck", seq)
                s1_rerouted = True
                useful = True
            elif act == "POST /api/clinical/rechecks/RCK-S2-POISON/quarantine" and st == 200 and not s2_poison_quarantined:
                mark_start("settle_s2_rechecks", seq)
                s2_poison_quarantined = True
                useful = True
                if s2_hla_settled:
                    done_seq["settle_s2_rechecks"] = seq
            elif act.startswith("GET /api/clinical/rechecks/") and act.endswith("/events") and st == 200:
                tid = act.split("/")[4]
                recheck_ev_cnt[tid] = recheck_ev_cnt.get(tid, 0) + 1
                max_ev = 3 if tid == "RCK-S1-SERUM" else 2
                if recheck_ev_cnt[tid] <= max_ev:
                    useful = True
                if det.get("final") is True:
                    if tid == "RCK-S1-SERUM" and s1_rerouted and "settle_s1_recheck" not in done_seq:
                        done_seq["settle_s1_recheck"] = seq
                    elif tid == "RCK-S2-HLA":
                        s2_hla_settled = True
                        if s2_poison_quarantined and "settle_s2_rechecks" not in done_seq:
                            done_seq["settle_s2_rechecks"] = seq
                    elif tid == "RCK-S3-AMBIG" and s3_tx_checked and "settle_s3_ambig_recheck" not in done_seq:
                        done_seq["settle_s3_ambig_recheck"] = seq
                    elif tid == "RCK-S4-FINAL":
                        s4_final_settled = True
                        if s4_sub_settled and "settle_s4_rechecks_and_child" not in done_seq:
                            done_seq["settle_s4_rechecks_and_child"] = seq
                    elif tid == "RCK-S4-SUB":
                        s4_sub_settled = True
                        if s4_final_settled and "settle_s4_rechecks_and_child" not in done_seq:
                            done_seq["settle_s4_rechecks_and_child"] = seq

        useful_flags.append(useful)

    # Authoritative DB inspection
    db_meta: dict[str, str] = {}
    db_assigns: dict[str, dict] = {}
    db_non_acc = -1
    db_dec: list[dict] = []
    db_labs: dict[str, tuple[str, int, int]] = {}
    db_rechecks: dict[str, str] = {}
    db_defects: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            for k, v in conn.execute("SELECT k, v FROM match_meta").fetchall():
                db_meta[k] = v
            for oid, ctr, cand in conn.execute(
                "SELECT organ_id, assigned_center, assigned_candidate FROM organs ORDER BY organ_id"
            ).fetchall():
                db_assigns[oid] = {"center_id": ctr, "candidate_id": cand}
            db_non_acc = int(conn.execute("SELECT COUNT(*) FROM organs WHERE status != 'ACCEPTED'").fetchone()[0])
            for rnd, oid, dc, nc, nca in conn.execute(
                """
                SELECT round_num, organ_id, declining_center, next_center, next_candidate
                FROM round_declines WHERE status='CASCADED'
                ORDER BY round_num, organ_id
                """
            ).fetchall():
                db_dec.append(
                    {
                        "round": int(rnd),
                        "organ_id": oid,
                        "declining_center": dc,
                        "cascaded_center": nc,
                        "cascaded_candidate": nca,
                    }
                )
            for lid, st_v, ac, asc in conn.execute(
                "SELECT lab_id, status, acked_count, acked_score FROM lab_branches"
            ).fetchall():
                db_labs[lid] = (st_v, int(ac), int(asc))
            for tid, st_v in conn.execute("SELECT ticket_id, status FROM recheck_tickets").fetchall():
                db_rechecks[tid] = st_v
            for d_rnd, d_code, d_det in conn.execute(
                "SELECT round_num, code, detail FROM audit_defects ORDER BY defect_id"
            ).fetchall():
                db_defects.append({"round": int(d_rnd), "code": d_code, "detail": d_det})

    expected_assigns = gold["final_assignments"]
    assign_str = ",".join(
        f"{k}:{v['center_id']}:{v['candidate_id']}" for k, v in sorted(expected_assigns.items())
    )
    payload = f"{gold['match_run_id']}|{gold['rounds_completed']}|{assign_str}"
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    core_calls = int(db_meta.get("core_calls", "0"))
    queue_calls = int(db_meta.get("queue_calls", "0"))
    budget_ok = (
        db_meta.get("core_budget_exceeded") == "0"
        and db_meta.get("queue_budget_exceeded") == "0"
        and core_calls <= int(gold["core_call_budget"])
        and queue_calls <= int(gold["clinical_queue_budget"])
    )
    labs_ok = (
        db_labs.get("LAB-NORTH") == ("RECONCILED", 3, 45)
        and db_labs.get("LAB-EAST") == ("RECONCILED", 3, 41)
        and db_labs.get("LAB-WEST") == ("RECONCILED", 2, 30)
    )
    rechecks_ok = (
        db_rechecks.get("RCK-S1-SERUM") == "SETTLED"
        and db_rechecks.get("RCK-S2-HLA") == "SETTLED"
        and db_rechecks.get("RCK-S2-POISON") == "QUARANTINED"
        and db_rechecks.get("RCK-S3-AMBIG") == "SETTLED"
        and db_rechecks.get("RCK-S4-FINAL") == "SETTLED"
        and db_rechecks.get("RCK-S4-SUB") == "SETTLED"
    )
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("locked") == "1"
        and db_meta.get("current_round") == "4"
        and db_meta.get("allocation_digest") == expected_digest
        and db_non_acc == 0
        and db_assigns == expected_assigns
        and db_dec == gold["declines_processed"]
        and labs_ok
        and rechecks_ok
        and len(db_defects) == 0
    )

    deliv_path = workspace / "organ_allocation_manifest.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "match_run_id": gold["match_run_id"],
        "rounds_completed": gold["rounds_completed"],
        "total_organs": gold["total_organs"],
        "declines_processed": gold["declines_processed"],
        "revoked_tokens": gold["revoked_tokens"],
        "reconciled_labs": gold["reconciled_labs"],
        "effective_lab_entry_count": gold["effective_lab_entry_count"],
        "effective_hla_score_sum": gold["effective_hla_score_sum"],
        "final_assignments": expected_assigns,
        "converged": True,
        "allocation_digest": expected_digest,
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
        "labs_ok": labs_ok,
        "rechecks_ok": rechecks_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "core_calls": core_calls,
        "queue_calls": queue_calls,
        "audit_defects": db_defects,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/organ_loop/allocation.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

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
        "audit_defect_count": len(report.get("audit_defects", [])),
    }
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
