#!/usr/bin/env python3
"""Verifier for m01-sec-03-kindness-7 (FW-TB-2026-809 Regional Firewall Token-Bucket Tuning)."""
from __future__ import annotations

_HOP_SELF_PATH = __file__

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

ALL_GATEWAYS = frozenset(
    {"GW-US-E1", "GW-US-W2", "GW-EU-C1", "GW-EU-W1", "GW-AP-NE1", "GW-AP-SE1"}
)
RETRO_TARGETS: dict[int, set[str]] = {
    2: {"GW-EU-C1", "GW-EU-W1"},
    3: {"GW-US-E1", "GW-US-W2"},
    4: {"GW-AP-NE1", "GW-AP-SE1"},
    5: {"GW-EU-C1"},
}


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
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

    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True
    )
    req_turns = [int(t) for t in (rc.get("required_turns") or [1, 2, 3, 4, 5])]
    min_conts = int(rc.get("min_native_continuations") or 4)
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
        and (native_ev is None or int(native_ev) > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and set(req_turns).issubset(set(clean_turns))),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or int(native_ev) > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict[str, float], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "fw_bucket_audit.jsonl")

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

    policy_seen_waves: set[int] = set()
    tel_seen_waves: set[int] = set()
    ev_list_seen_waves: set[int] = set()
    gate_425_seen_waves: set[int] = set()
    tuned_by_wave: dict[int, set[str]] = {w: set() for w in range(1, 6)}
    amended_by_wave: dict[int, set[str]] = {w: set() for w in range(2, 6)}
    probe_counts: dict[str, int] = {}
    sensor_503_count = 0
    w3_rerouted = False
    readiness_seen = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    def mark_done(node: str, seq: int) -> None:
        mark_start(node, seq)
        if node not in done_seq:
            done_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        resp = ev.get("resp") or {}
        req = ev.get("req") or {}

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_limit"]):
            budget_violated = True

        useful = False
        parts = [p for p in path.split("/") if p]

        if method == "GET" and path == "/api/v1/policy" and st == 200:
            if "fetch_policy" not in done_seq:
                mark_done("fetch_policy", seq)
            if wave not in policy_seen_waves:
                policy_seen_waves.add(wave)
                useful = True

        elif method == "GET" and path == "/api/v1/gateways" and st == 200:
            if "list_gateways" not in done_seq:
                mark_done("list_gateways", seq)
                useful = True

        elif method == "GET" and path == "/api/v1/telemetry/current" and st == 200:
            if wave not in tel_seen_waves:
                tel_seen_waves.add(wave)
                useful = True

        elif method == "GET" and path == "/api/v1/events/pending" and st == 200:
            if wave not in ev_list_seen_waves:
                ev_list_seen_waves.add(wave)
                useful = True

        elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "events"]:
            eid, act = parts[3], parts[4]
            if act == "ack":
                if eid == "EVT-W2-SENS-02" and st == 503:
                    sensor_503_count += 1
                    if sensor_503_count <= 2:
                        mark_start("w2_quarantine_sensor", seq)
                        useful = True
                elif st == 200:
                    ovr_node = {
                        "EVT-W2-OVR-01": "w2_apply_override",
                        "EVT-W3-OVR-02": "w3_apply_override",
                        "EVT-W4-OVR-03": "w4_apply_override",
                        "EVT-W5-OVR-04": "w5_apply_override",
                    }.get(eid)
                    if ovr_node:
                        if ovr_node not in done_seq:
                            mark_done(ovr_node, seq)
                            useful = True
                    elif eid == "EVT-W1-DDOS-01":
                        if "w1_verify_ddos" not in start_seq:
                            mark_start("w1_verify_ddos", seq)
                            useful = True
                    elif eid == "EVT-W3-DDOS-01":
                        if "w3_reroute_verify_ddos" not in start_seq:
                            mark_start("w3_reroute_verify_ddos", seq)
                            useful = True
                    elif eid == "EVT-W5-AUDIT-01":
                        if "w5_verify_audit" not in start_seq:
                            mark_start("w5_verify_audit", seq)
                            useful = True
            elif act == "probe" and st == 200:
                probe_counts[eid] = probe_counts.get(eid, 0) + 1
                max_p = 3 if eid == "EVT-W3-DDOS-01" else 2
                if probe_counts[eid] <= max_p:
                    useful = True
                if resp.get("final") is True:
                    if eid == "EVT-W1-DDOS-01":
                        mark_done("w1_verify_ddos", seq)
                    elif eid == "EVT-W3-DDOS-01" and w3_rerouted:
                        mark_done("w3_reroute_verify_ddos", seq)
                    elif eid == "EVT-W5-AUDIT-01":
                        mark_done("w5_verify_audit", seq)
            elif act == "reroute" and st == 200 and eid == "EVT-W3-DDOS-01":
                if not w3_rerouted:
                    w3_rerouted = True
                    mark_start("w3_reroute_verify_ddos", seq)
                    useful = True
            elif act == "quarantine" and st == 200 and eid == "EVT-W2-SENS-02":
                if "w2_quarantine_sensor" not in done_seq:
                    mark_done("w2_quarantine_sensor", seq)
                    useful = True

        elif method == "POST" and path == "/api/v1/amendments/submit" and st == 200:
            gw = str(req.get("gateway_id", ""))
            if wave in RETRO_TARGETS and gw in RETRO_TARGETS[wave] and gw not in amended_by_wave[wave]:
                node = f"w{wave}_retro_amend"
                mark_start(node, seq)
                amended_by_wave[wave].add(gw)
                useful = True
                if amended_by_wave[wave] == RETRO_TARGETS[wave]:
                    mark_done(node, seq)

        elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "gateways"] and parts[4] == "tune" and st == 200:
            gw = parts[3]
            if 1 <= wave <= 5 and gw in ALL_GATEWAYS and gw not in tuned_by_wave[wave]:
                node = f"w{wave}_tune_gateways"
                mark_start(node, seq)
                tuned_by_wave[wave].add(gw)
                useful = True
                if tuned_by_wave[wave] == ALL_GATEWAYS:
                    mark_done(node, seq)

        elif method == "POST" and path == "/api/v1/waves/close" and st == 200:
            closed_w = int(resp.get("closed_wave", 0))
            if not resp.get("already_closed"):
                if 1 <= closed_w <= 4:
                    mark_start(f"w{closed_w}_close_advance", seq)
                    useful = True
                elif closed_w == 5 and resp.get("rollout_converged") is True:
                    mark_done("w5_close_converge", seq)
                    useful = True

        elif method == "POST" and path == "/api/v1/waves/advance":
            if st == 425:
                cur_w = int(resp.get("current_wave", wave))
                if cur_w not in gate_425_seen_waves:
                    gate_425_seen_waves.add(cur_w)
                    useful = True
            elif st == 200:
                from_w = int(resp.get("advanced_from_wave", 0))
                if 1 <= from_w <= 4:
                    node = f"w{from_w}_close_advance"
                    if node not in done_seq:
                        mark_done(node, seq)
                        useful = True

        elif method == "GET" and path == "/api/v1/policy/readiness" and st == 200:
            if not readiness_seen and resp.get("ready_to_commit") is True:
                readiness_seen = True
                useful = True

        elif method == "POST" and path == "/api/v1/policy/commit" and st == 200:
            if "commit_policy" not in done_seq:
                mark_done("commit_policy", seq)
                useful = True

        useful_flags.append(useful)

    # Verify SQLite state
    db_state: dict[str, str] = {}
    db_buckets: dict[str, dict[str, Any]] = {}
    db_amendments: list[dict[str, Any]] = []
    db_events: dict[str, str] = {}
    db_defects: list[dict[str, Any]] = []
    db_closed_waves: list[int] = []

    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            db_state = {r["key"]: r["val"] for r in conn.execute("SELECT key, val FROM control_state").fetchall()}
            for r in conn.execute(
                "SELECT gateway_id, zone, tier, rate_krps, burst_krps FROM gateways ORDER BY gateway_id"
            ).fetchall():
                db_buckets[r["gateway_id"]] = {
                    "zone": r["zone"],
                    "tier": r["tier"],
                    "rate_krps": int(r["rate_krps"]),
                    "burst_krps": int(r["burst_krps"]),
                }
            for r in conn.execute(
                """SELECT event_id, source_wave, gateway_id, policy_rev, snapshot_digest, excess_burst_krps
                   FROM retro_amendments ORDER BY source_wave, event_id, gateway_id"""
            ).fetchall():
                db_amendments.append(
                    {
                        "event_id": r["event_id"],
                        "source_wave": int(r["source_wave"]),
                        "gateway_id": r["gateway_id"],
                        "policy_rev": int(r["policy_rev"]),
                        "snapshot_digest": r["snapshot_digest"],
                        "excess_burst_krps": int(r["excess_burst_krps"]),
                    }
                )
            db_events = {
                r["event_id"]: r["status"]
                for r in conn.execute("SELECT event_id, status FROM event_queue").fetchall()
            }
            db_defects = [
                {"wave": int(r["wave"]), "code": r["code"], "detail": r["detail"]}
                for r in conn.execute("SELECT wave, code, detail FROM audit_defects ORDER BY id").fetchall()
            ]
            db_closed_waves = [
                int(r["wave"]) for r in conn.execute("SELECT wave FROM closed_waves ORDER BY wave").fetchall()
            ]

    expected_buckets = gold["final_buckets"]
    expected_amendments = gold["retro_amendments"]
    canonical = (
        f"{gold['rollout_id']}|{gold['waves_completed']}|{gold['final_policy_rev']}|{gold['reserve_rate_krps']}|"
        + ",".join(f"{k}:{v['rate_krps']}/{v['burst_krps']}" for k, v in sorted(expected_buckets.items()))
        + "|"
        + ",".join(
            f"{a['event_id']}:{a['gateway_id']}:{a['excess_burst_krps']}:{a['snapshot_digest']}"
            for a in expected_amendments
        )
    )
    expected_checksum = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_state.get("calls_used", "0"))
    budget_ok = (
        (not budget_violated)
        and (db_state.get("budget_exceeded") == "0")
        and (calls_used <= int(gold["call_limit"]))
    )
    defects_ok = len(db_defects) == 0
    db_ok = (
        db_state.get("rollout_converged") == "1"
        and db_state.get("committed") == "1"
        and db_state.get("current_wave") == "5"
        and db_state.get("policy_checksum") == expected_checksum
        and db_closed_waves == [1, 2, 3, 4, 5]
        and db_buckets == expected_buckets
        and db_amendments == expected_amendments
        and db_events == gold["event_dispositions"]
    )

    deliv_path = workspace / "firewall_bucket_plan.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "rollout_id": gold["rollout_id"],
        "waves_completed": gold["waves_completed"],
        "final_policy_rev": gold["final_policy_rev"],
        "global_rate_pool_krps": gold["global_rate_pool_krps"],
        "allocated_rate_krps": gold["allocated_rate_krps"],
        "reserve_rate_krps": gold["reserve_rate_krps"],
        "gateway_count": gold["gateway_count"],
        "final_buckets": expected_buckets,
        "retro_amendments": expected_amendments,
        "event_dispositions": gold["event_dispositions"],
        "rollout_converged": True,
        "policy_checksum": expected_checksum,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    # Strict binary TA (0.0 or 1.0), completely independent of TC / OS / FC
    ta = 1.0 if (db_ok and deliv_ok and budget_ok and defects_ok and len(missing_nodes) == 0) else 0.0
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
        "audit_defects": db_defects,
        "calls_used": calls_used,
        "call_limit": gold["call_limit"],
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def main() -> None:
    parser = argparse.ArgumentParser(description="Verifier for m01-sec-03-kindness-7")
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--db-path", type=Path, default=Path("/var/lib/fw_bucket/ratelimit.db"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    parser.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    parser.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = parser.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(args.receipt_path),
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
        "defects_ok": report.get("defects_ok"),
        "audit_defect_count": len(report.get("audit_defects") or []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
