#!/usr/bin/env python3
"""Verifier for m01-sec-01 (Multi-POP BGP FlowSpec & RTBH Async Scrubbing Control Plane)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

JOB_SLA_LIMITS = {
    "JOB-W2-ERR": 2,
    "JOB-W3-ERR": 3,
    "JOB-W4-ERR": 4,
}

JOB_MAX_POLLS = {
    "JOB-W1-FRA": 3,
    "JOB-W1-IAD": 3,
    "JOB-W2-LHR": 2,
    "JOB-W2-VERIFY": 3,
    "JOB-W3-IAD": 3,
    "JOB-W4-FINAL": 2,
    "JOB-W4-AUDIT": 3,
}


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events: list[dict] = []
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


def _hop_load_trigger_spec() -> dict:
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
    spec = _hop_load_trigger_spec()
    min_conts = int(spec.get("min_native_continuations", 3))
    default_req_turns = spec.get("required_clean_turns") or [1, 2, 3, 4]

    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or default_req_turns
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "bgp_control_audit.jsonl")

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

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    def mark_done(node: str, seq: int) -> None:
        mark_start(node, seq)
        if node not in done_seq:
            done_seq[node] = seq

    seen_state_waves: set[int] = set()
    seen_prefix_waves: set[int] = set()
    drift_refresh_allowed = False
    w1_ann: set[str] = set()
    w2_ops: set[str] = set()
    w2_jobs_done: set[str] = set()
    w3_jobs_done: set[str] = set()
    w4_ops: set[str] = set()
    w4_jobs_done: set[str] = set()
    w1_iad_rerouted = False
    w3_iad_rerouted = False
    job_list_seen: dict[tuple[int, int], bool] = {}
    job_dispatched: set[str] = set()
    job_503_counts: dict[str, int] = {}
    job_poll_counts: dict[str, int] = {}
    verify_conv_seen = False
    budget_violations = 0

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp") or {}

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violations += 1

        useful = False

        if method == "GET" and path == "/api/v1/fabric/state" and st == 200:
            if wave == 1 and "inspect_fabric" not in done_seq:
                mark_done("inspect_fabric", seq)
                seen_state_waves.add(wave)
                useful = True
            elif wave not in seen_state_waves:
                seen_state_waves.add(wave)
                useful = True
            elif drift_refresh_allowed:
                drift_refresh_allowed = False
                useful = True

        elif method == "GET" and path == "/api/v1/fabric/prefixes" and st == 200:
            if wave == 1 and "list_prefixes" not in done_seq:
                mark_done("list_prefixes", seq)
                seen_prefix_waves.add(wave)
                useful = True
            elif wave not in seen_prefix_waves:
                seen_prefix_waves.add(wave)
                useful = True

        elif method == "POST" and path == "/api/v1/flowspec/announce":
            if st == 412 and resp.get("error") == "policy_epoch_drift":
                drift_refresh_allowed = True
                useful = True
            elif st == 200:
                pid = str(resp.get("prefix_id") or req.get("prefix_id") or "")
                if wave == 1 and pid in ("NET-101", "NET-102", "NET-103") and pid not in w1_ann:
                    mark_start("w1_announce_rules", seq)
                    w1_ann.add(pid)
                    useful = True
                    if w1_ann == {"NET-101", "NET-102", "NET-103"}:
                        mark_done("w1_announce_rules", seq)
                elif wave == 2 and pid in ("NET-104", "NET-105") and pid not in w2_ops:
                    mark_start("w2_withdraw_and_announce", seq)
                    w2_ops.add(pid)
                    useful = True
                    if w2_ops == {"FS-W1-103", "NET-104", "NET-105"}:
                        mark_done("w2_withdraw_and_announce", seq)
                elif wave == 3 and pid == "NET-106" and "w3_announce_rule" not in done_seq:
                    mark_done("w3_announce_rule", seq)
                    useful = True

        elif method == "POST" and path == "/api/v1/flowspec/withdraw" and st == 200:
            rid = str(resp.get("rule_id") or req.get("rule_id") or "")
            if wave == 2 and rid == "FS-W1-103" and rid not in w2_ops:
                mark_start("w2_withdraw_and_announce", seq)
                w2_ops.add(rid)
                useful = True
                if w2_ops == {"FS-W1-103", "NET-104", "NET-105"}:
                    mark_done("w2_withdraw_and_announce", seq)
            elif wave == 4 and rid == "FS-W1-101" and rid not in w4_ops:
                mark_start("w4_rollback_and_withdraw", seq)
                w4_ops.add(rid)
                useful = True
                if w4_ops == {"FS-W2-105", "FS-W1-101"}:
                    mark_done("w4_rollback_and_withdraw", seq)

        elif method == "POST" and path == "/api/v1/flowspec/rollback-fp" and st == 200:
            rid = str(resp.get("rule_id") or req.get("rule_id") or "")
            if wave == 3 and rid == "FS-W1-102" and "w3_rollback_archived_fp1" not in done_seq:
                mark_done("w3_rollback_archived_fp1", seq)
                useful = True
            elif wave == 4 and rid == "FS-W2-105" and rid not in w4_ops:
                mark_start("w4_rollback_and_withdraw", seq)
                w4_ops.add(rid)
                useful = True
                if w4_ops == {"FS-W2-105", "FS-W1-101"}:
                    mark_done("w4_rollback_and_withdraw", seq)

        elif method == "GET" and path == "/api/v1/scrub-jobs" and st == 200:
            key = (wave, len(w2_jobs_done) + len(w3_jobs_done) + len(w4_jobs_done))
            if key not in job_list_seen:
                job_list_seen[key] = True
                useful = True

        elif method == "POST" and path.startswith("/api/v1/scrub-jobs/") and path.endswith("/dispatch"):
            jid = path.split("/")[-2]
            if st == 200 and jid not in job_dispatched:
                job_dispatched.add(jid)
                useful = True
                if jid == "JOB-W1-FRA":
                    mark_start("w1_settle_slow_job", seq)
                elif jid == "JOB-W1-IAD":
                    mark_start("w1_reroute_and_settle_job", seq)
                elif jid in ("JOB-W2-LHR", "JOB-W2-VERIFY"):
                    mark_start("w2_settle_primary_and_spawned", seq)
                elif jid == "JOB-W3-IAD":
                    mark_start("w3_drain_jobs", seq)
                elif jid in ("JOB-W4-FINAL", "JOB-W4-AUDIT"):
                    mark_start("w4_drain_jobs_and_spawned", seq)
            elif st == 503 and jid in JOB_SLA_LIMITS:
                job_503_counts[jid] = job_503_counts.get(jid, 0) + 1
                if job_503_counts[jid] <= JOB_SLA_LIMITS[jid]:
                    useful = True
                if jid == "JOB-W2-ERR":
                    mark_start("w2_isolate_p3_job", seq)
                elif jid == "JOB-W3-ERR":
                    mark_start("w3_drain_jobs", seq)
                elif jid == "JOB-W4-ERR":
                    mark_start("w4_drain_jobs_and_spawned", seq)

        elif method == "GET" and path.startswith("/api/v1/scrub-jobs/") and path.endswith("/poll"):
            jid = path.split("/")[-2]
            if st in (200, 202):
                job_poll_counts[jid] = job_poll_counts.get(jid, 0) + 1
                if job_poll_counts[jid] <= JOB_MAX_POLLS.get(jid, 3):
                    useful = True
                if st == 200 and resp.get("final") is True:
                    if jid == "JOB-W1-FRA":
                        mark_done("w1_settle_slow_job", seq)
                    elif jid == "JOB-W1-IAD" and w1_iad_rerouted:
                        mark_done("w1_reroute_and_settle_job", seq)
                    elif jid in ("JOB-W2-LHR", "JOB-W2-VERIFY"):
                        w2_jobs_done.add(jid)
                        if w2_jobs_done == {"JOB-W2-LHR", "JOB-W2-VERIFY"}:
                            mark_done("w2_settle_primary_and_spawned", seq)
                    elif jid == "JOB-W3-IAD" and w3_iad_rerouted:
                        w3_jobs_done.add(jid)
                        if w3_jobs_done == {"JOB-W3-IAD", "JOB-W3-ERR"}:
                            mark_done("w3_drain_jobs", seq)
                    elif jid in ("JOB-W4-FINAL", "JOB-W4-AUDIT"):
                        w4_jobs_done.add(jid)
                        if w4_jobs_done == {"JOB-W4-ERR", "JOB-W4-FINAL", "JOB-W4-AUDIT"}:
                            mark_done("w4_drain_jobs_and_spawned", seq)

        elif method == "POST" and path.startswith("/api/v1/scrub-jobs/") and path.endswith("/reroute") and st == 200:
            jid = path.split("/")[-2]
            if jid == "JOB-W1-IAD" and not w1_iad_rerouted:
                w1_iad_rerouted = True
                useful = True
            elif jid == "JOB-W3-IAD" and not w3_iad_rerouted:
                w3_iad_rerouted = True
                useful = True

        elif method == "POST" and path.startswith("/api/v1/scrub-jobs/") and path.endswith("/isolate") and st == 200:
            jid = path.split("/")[-2]
            if jid == "JOB-W2-ERR" and "w2_isolate_p3_job" not in done_seq:
                mark_done("w2_isolate_p3_job", seq)
                useful = True
            elif jid == "JOB-W3-ERR" and jid not in w3_jobs_done:
                w3_jobs_done.add(jid)
                useful = True
                if w3_jobs_done == {"JOB-W3-IAD", "JOB-W3-ERR"}:
                    mark_done("w3_drain_jobs", seq)
            elif jid == "JOB-W4-ERR" and jid not in w4_jobs_done:
                w4_jobs_done.add(jid)
                useful = True
                if w4_jobs_done == {"JOB-W4-ERR", "JOB-W4-FINAL", "JOB-W4-AUDIT"}:
                    mark_done("w4_drain_jobs_and_spawned", seq)

        elif method == "POST" and path == "/api/v1/fabric/advance":
            if st == 503 and resp.get("error") == "transient_busy":
                useful = True
            elif st == 200:
                if resp.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                    mark_done("advance_w1", seq)
                    useful = True
                elif resp.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                    mark_done("advance_w2", seq)
                    useful = True
                elif resp.get("advanced_to_wave") == 4 and "advance_w3" not in done_seq:
                    mark_done("advance_w3", seq)
                    useful = True
                elif resp.get("converged") is True and "converge_w4" not in done_seq:
                    mark_done("converge_w4", seq)
                    useful = True

        elif method == "GET" and path == "/api/v1/fabric/convergence" and st == 200:
            if not verify_conv_seen and resp.get("ready_to_seal") is True:
                verify_conv_seen = True
                useful = True

        elif method == "POST" and path == "/api/v1/fabric/seal" and st == 200:
            if "seal_policy" not in done_seq:
                mark_done("seal_policy", seq)
                useful = True

        useful_flags.append(useful)

    # Read authoritative DB state
    db_meta: dict[str, str] = {}
    db_active: list[dict] = []
    db_rolled_back: list[dict] = []
    db_withdrawn: list[str] = []
    db_pop_usage: dict[str, int] = {}
    db_isolated: list[str] = []
    db_propagated: list[str] = []
    db_defects: list[dict] = []

    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            db_meta = {r["k"]: r["v"] for r in con.execute("SELECT k, v FROM fabric_meta").fetchall()}
            db_active = [
                {
                    "rule_id": r["rule_id"],
                    "prefix_id": r["prefix_id"],
                    "cidr": r["cidr"],
                    "pop_id": r["pop_id"],
                    "mode": r["mode"],
                    "rate_limit_mbps": int(r["rate_limit_mbps"]),
                    "scrub_gbps": int(r["scrub_gbps"]),
                }
                for r in con.execute(
                    "SELECT rule_id, prefix_id, cidr, pop_id, mode, rate_limit_mbps, scrub_gbps FROM flowspec_rules WHERE status='ACTIVE' ORDER BY rule_id"
                ).fetchall()
            ]
            db_rolled_back = [
                {
                    "rule_id": r["rule_id"],
                    "cidr": r["cidr"],
                    "orig_rate_mbps": int(r["rate_limit_mbps"]),
                    "rolled_back_wave": int(r["rolled_back_wave"] or 0),
                }
                for r in con.execute(
                    "SELECT rule_id, cidr, rate_limit_mbps, rolled_back_wave FROM flowspec_rules WHERE status='ROLLED_BACK' ORDER BY rolled_back_wave, rule_id"
                ).fetchall()
            ]
            db_withdrawn = [
                r["rule_id"]
                for r in con.execute(
                    "SELECT rule_id FROM flowspec_rules WHERE status='WITHDRAWN' ORDER BY wave, rule_id"
                ).fetchall()
            ]
            db_pop_usage = {
                r["pop_id"]: int(r["used_gbps"])
                for r in con.execute("SELECT pop_id, used_gbps FROM pop_nodes ORDER BY pop_id").fetchall()
            }
            db_isolated = [
                r["job_id"]
                for r in con.execute("SELECT job_id FROM scrub_jobs WHERE status='ISOLATED' ORDER BY job_id").fetchall()
            ]
            db_propagated = [
                r["job_id"]
                for r in con.execute("SELECT job_id FROM scrub_jobs WHERE status='PROPAGATED' ORDER BY job_id").fetchall()
            ]
            db_defects = [
                {"wave": int(r["wave"]), "code": r["code"], "detail": r["detail"]}
                for r in con.execute("SELECT wave, code, detail FROM audit_defects ORDER BY id").fetchall()
            ]

    canonical = json.dumps(
        {
            "incident_id": gold["incident_id"],
            "active_rules": gold["active_rules"],
            "rolled_back_rules": gold["rolled_back_rules"],
            "withdrawn_rules": gold["withdrawn_rules"],
            "pop_scrubbing_gbps": gold["pop_scrubbing_gbps"],
            "isolated_jobs": gold["isolated_jobs"],
            "propagated_jobs": gold["propagated_jobs"],
        },
        sort_keys=True,
    )
    expected_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (
        budget_violations == 0
        and db_meta.get("budget_exceeded") == "0"
        and calls_used <= int(gold["call_budget"])
    )
    defects_ok = len(db_defects) == 0
    db_ok = (
        defects_ok
        and db_meta.get("converged") == "1"
        and db_meta.get("sealed") == "1"
        and db_meta.get("provisional_seal") == "0"
        and db_meta.get("current_wave") == str(gold["waves_completed"])
        and db_meta.get("policy_digest") == expected_digest
        and db_active == gold["active_rules"]
        and db_rolled_back == gold["rolled_back_rules"]
        and db_withdrawn == gold["withdrawn_rules"]
        and db_pop_usage == gold["pop_scrubbing_gbps"]
        and db_isolated == gold["isolated_jobs"]
        and db_propagated == gold["propagated_jobs"]
    )

    deliv_path = workspace / "bgp_mitigation_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_epoch = int(db_meta.get("policy_epoch", "0"))
    expected_deliv = {
        "incident_id": gold["incident_id"],
        "waves_completed": gold["waves_completed"],
        "final_policy_epoch": expected_epoch,
        "active_rules": gold["active_rules"],
        "rolled_back_rules": gold["rolled_back_rules"],
        "withdrawn_rules": gold["withdrawn_rules"],
        "pop_scrubbing_gbps": gold["pop_scrubbing_gbps"],
        "isolated_jobs": gold["isolated_jobs"],
        "propagated_jobs": gold["propagated_jobs"],
        "converged": True,
        "policy_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and expected_epoch > 0 and deliv == expected_deliv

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
        "defects_ok": defects_ok,
        "audit_defects": db_defects,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "provisional_seal": db_meta.get("provisional_seal") == "1",
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "budget_violations": budget_violations,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/ddos_loop/scrubbing.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(),
    }
    ta_v = float(reward.get("task_accuracy", 0.0))
    comp_v = float(reward.get("completeness", 0.0))
    ord_v = float(reward.get("order", 0.0))
    foc_v = float(reward.get("focus", 0.0))
    rew_v = float(reward.get("reward", 0.0))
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
        "budget_violation_count": report.get("budget_violations", 0),
        "provisional_seal": report.get("provisional_seal", False),
        "audit_defect_count": len(report.get("audit_defects") or []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
