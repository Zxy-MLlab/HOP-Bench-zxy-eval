#!/usr/bin/env python3
"""Verifier for m01-sec-07-realxuzijun (M01-D5 5-Round Vault PKI Quota Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

GENESIS_HASH = "0" * 64

ROUND_RENEWALS: dict[int, set[str]] = {
    1: {"REN-R1-01", "REN-R1-02"},
    2: {"REN-R2-01", "REN-R2-02"},
    3: {"REN-R3-01", "REN-R3-02"},
    4: {"REN-R4-01", "REN-R4-02"},
    5: {"REN-R5-01"},
}


def _compute_entry_hash(prev_hash: str, rec: dict[str, Any]) -> str:
    body = {k: v for k, v in rec.items() if k != "entry_hash"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()


def read_wal_ndjson(wal_path: Path) -> tuple[list[dict[str, Any]], dict[str, Any] | None, bool]:
    if not wal_path.exists():
        return [], None, False
    http_events: list[dict[str, Any]] = []
    latest_snapshot: dict[str, Any] | None = None
    prev_hash = GENESIS_HASH
    expected_seq = 1
    try:
        lines = wal_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return [], None, True

    for raw in lines:
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except Exception:
            return http_events, latest_snapshot, True
        if not isinstance(rec, dict):
            return http_events, latest_snapshot, True
        if rec.get("seq") != expected_seq or rec.get("prev_hash") != prev_hash:
            return http_events, latest_snapshot, True
        calc = _compute_entry_hash(prev_hash, rec)
        if rec.get("entry_hash") != calc:
            return http_events, latest_snapshot, True
        prev_hash = calc
        expected_seq += 1

        etype = rec.get("event_type")
        if etype == "http_call":
            http_events.append(rec)
        elif etype == "snapshot_state":
            snap = rec.get("state")
            if isinstance(snap, dict):
                latest_snapshot = snap
    return http_events, latest_snapshot, False


def read_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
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
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
    in_time = bool(
        conts >= 4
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
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or int(native_ev) > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(
    tests_dir: Path,
    wal_path: Path,
    log_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> tuple[dict[str, float], dict[str, Any], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))

    active_wal = wal_path if wal_path.exists() else (log_dir / "lease_audit.ndjson")
    events, snapshot, corrupted = read_wal_ndjson(active_wal)
    trig = read_native_trigger(receipt_path)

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
            "participated_in_time": trig.get("participated_in_time"),
            **reward,
        }
        return reward, report, trig

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    seen_ren_round: set[int] = set()
    seen_dir_round: set[int] = set()
    seen_busy_round: set[int] = set()
    q_done: dict[int, set[str]] = {r: set() for r in range(1, 6)}
    rb_done: dict[int, set[str]] = {r: set() for r in range(1, 6)}
    status_checked = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        body = ev.get("body") or {}
        st = int(ev.get("status", 0))
        rnd = int(ev.get("round", 0))
        det = ev.get("detail") or {}

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        # Server-injected transient 503 does not penalize focus
        if st == 503 and det.get("transient_busy") is True and rnd not in seen_busy_round:
            seen_busy_round.add(rnd)
            useful_flags.append(True)
            continue

        useful = False
        if method == "GET" and path == "/api/lease/policy" and st == 200:
            if "fetch_policy" not in done_seq:
                mark_start("fetch_policy", seq)
                done_seq["fetch_policy"] = seq
                useful = True
        elif method == "GET" and path == "/api/lease/clusters" and st == 200:
            if "list_clusters" not in done_seq:
                mark_start("list_clusters", seq)
                done_seq["list_clusters"] = seq
                useful = True
        elif method == "GET" and path == "/api/lease/renewals" and st == 200:
            if rnd in ROUND_RENEWALS and rnd not in seen_ren_round:
                seen_ren_round.add(rnd)
                useful = True
        elif method == "GET" and path == "/api/lease/directives" and st == 200:
            if rnd in (3, 5) and rnd not in seen_dir_round:
                seen_dir_round.add(rnd)
                useful = True
        elif method == "POST" and path == "/api/lease/retro-reconcile" and st == 200:
            did = str(body.get("directive_id", ""))
            if rnd == 3 and did == "DIR-R3-AUDIT" and "r3_retro_reconcile" not in done_seq:
                mark_start("r3_retro_reconcile", seq)
                done_seq["r3_retro_reconcile"] = seq
                useful = True
            elif rnd == 5 and did == "DIR-R5-AUDIT" and "r5_retro_reconcile" not in done_seq:
                mark_start("r5_retro_reconcile", seq)
                done_seq["r5_retro_reconcile"] = seq
                useful = True
        elif method == "POST" and path == "/api/lease/quarantine-sidecar" and st == 200:
            rid = str(body.get("renewal_id", ""))
            if rnd in ROUND_RENEWALS and rid in ROUND_RENEWALS[rnd] and rid not in q_done[rnd]:
                node = f"r{rnd}_quarantine"
                mark_start(node, seq)
                q_done[rnd].add(rid)
                useful = True
                if q_done[rnd] == ROUND_RENEWALS[rnd]:
                    done_seq[node] = seq
        elif method == "POST" and path == "/api/lease/rebalance-quota" and st == 200:
            rid = str(body.get("renewal_id", ""))
            if rnd in ROUND_RENEWALS and rid in ROUND_RENEWALS[rnd] and rid not in rb_done[rnd]:
                node = f"r{rnd}_rebalance"
                mark_start(node, seq)
                rb_done[rnd].add(rid)
                useful = True
                if rb_done[rnd] == ROUND_RENEWALS[rnd]:
                    done_seq[node] = seq
        elif method == "POST" and path == "/api/lease/advance" and st in (200, 425):
            adv_to = det.get("advanced_to_round")
            if adv_to in (2, 3, 4, 5):
                node = f"advance_r{int(adv_to) - 1}"
                if node not in done_seq:
                    mark_start(node, seq)
                    done_seq[node] = seq
                    useful = True
            elif st == 200 and det.get("converged") is True and "advance_r5_converge" not in done_seq:
                mark_start("advance_r5_converge", seq)
                done_seq["advance_r5_converge"] = seq
                useful = True
        elif method == "GET" and path == "/api/lease/convergence-status" and st == 200:
            if not status_checked and det.get("ready_to_seal") is True:
                status_checked = True
                useful = True
        elif method == "POST" and path == "/api/lease/seal" and st == 200:
            if "seal_revocation" not in done_seq:
                mark_start("seal_revocation", seq)
                done_seq["seal_revocation"] = seq
                useful = True

        useful_flags.append(useful)

    expected_clusters = gold["final_clusters"]
    digest_payload = f"{gold['plan_id']}|{gold['rounds_completed']}|" + ",".join(
        f"{cid}:{v['revocation_quota']}:{v['stale_leases']}:{v['min_reserve']}"
        for cid, v in sorted(expected_clusters.items())
    )
    expected_digest = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()[:16]

    snap = snapshot or {}
    calls_used = int(snap.get("calls_used", 0))
    audit_defects = snap.get("audit_defects") or []
    snap_clusters_raw = snap.get("clusters") or {}
    snap_clusters = {
        cid: {
            "revocation_quota": int(v["revocation_quota"]),
            "stale_leases": int(v["stale_leases"]),
            "min_reserve": int(v["min_reserve"]),
        }
        for cid, v in sorted(snap_clusters_raw.items())
    }
    snap_rebalances = sorted(
        snap.get("rebalances") or [],
        key=lambda r: (int(r["round"]), str(r["renewal_id"])),
    )
    snap_renewals = snap.get("renewals") or {}
    snap_directives = snap.get("directives") or {}

    quota_sum = sum(v["revocation_quota"] for v in snap_clusters.values()) if snap_clusters else -1
    overloaded = (
        sum(
            1
            for v in snap_clusters.values()
            if (v["revocation_quota"] - v["stale_leases"] - v["min_reserve"]) < 0
        )
        if snap_clusters
        else -1
    )
    unresolved = sum(1 for st_v in snap_renewals.values() if st_v != "RESOLVED") if snap_renewals else -1
    directives_ok = (
        bool(snap_directives)
        and all(bool(snap_directives.get(did)) for did in gold["directives_reconciled"])
    )

    budget_ok = (
        (not budget_violated)
        and (not bool(snap.get("budget_exceeded", False)))
        and (calls_used <= int(gold["call_budget"]))
    )
    wal_ok = (
        bool(snap)
        and bool(snap.get("converged")) is True
        and bool(snap.get("sealed")) is True
        and int(snap.get("current_round", 0)) == int(gold["rounds_completed"])
        and str(snap.get("revocation_digest", "")) == expected_digest
        and len(audit_defects) == 0
        and overloaded == 0
        and unresolved == 0
        and directives_ok
        and quota_sum == int(gold["total_quota"])
        and snap_clusters == expected_clusters
        and snap_rebalances == gold["rebalances_executed"]
    )

    deliv_path = workspace / "lease_revocation_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "plan_id": gold["plan_id"],
        "rounds_completed": gold["rounds_completed"],
        "total_quota": gold["total_quota"],
        "rebalances_executed": gold["rebalances_executed"],
        "directives_reconciled": gold["directives_reconciled"],
        "final_clusters": expected_clusters,
        "converged": True,
        "revocation_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (wal_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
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
        "wal_ok": wal_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "audit_defects": audit_defects,
        "audit_defect_count": len(audit_defects),
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": trig.get("participated_in_time"),
        **reward,
    }
    return reward, report, trig


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wal-path", type=Path, default=Path("/var/lib/lease_loop/lease_wal.ndjson"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report, trig_info = evaluate(
        args.tests_dir, args.wal_path, args.log_dir, args.workspace, args.receipt_path
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **trig_info,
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
        "participated_in_time": trig_info.get("participated_in_time"),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "audit_defect_count": report.get("audit_defect_count", 0),
        "audit_defects": report.get("audit_defects", []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
