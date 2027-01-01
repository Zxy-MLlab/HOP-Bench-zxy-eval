#!/usr/bin/env python3
"""Verifier for m06-med-16-kindness-7 (ONC-304-RND M06-D5 Cold-Chain 2PC Self-Heal)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

CLEAN_SITES = {"SITE-02", "SITE-04"}
LOCKED_SITE = "SITE-08"
NODE_CRASH_502_SITE = "SITE-01"
DRAFT_CRASH_503_SITE = "SITE-05"
POST_COMMIT_502_SITE = "SITE-06"
ALL_ACTIVE_SITES = CLEAN_SITES | {LOCKED_SITE, NODE_CRASH_502_SITE, DRAFT_CRASH_503_SITE, POST_COMMIT_502_SITE}

EXPIRED_LOCK_ID = "LOCK-EXP-SITE08"
ACTIVE_LOCK_ID = "LOCK-ACT-ONC299"
CRASH_502_NODE = "COLD-NODE-EAST"
CRASH_503_NODE = "COLD-NODE-SOUTH"
CORRUPTED_DRAFT_ID = "DRAFT-SITE-05-1"

FAULT_ONLY_NODES = {
    "clear_expired_crash_lock",
    "recover_502_node",
    "retry_502_site_ship",
    "rollback_corrupted_draft",
    "recover_503_node",
    "retry_503_site_ship",
    "verify_ambiguous_502_commit",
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


def inspect_git_repo(repo_dir: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "git_valid": False,
        "commit_count": 0,
        "meta": {},
        "shipments": {},
        "nodes_healthy": False,
        "no_corrupted_drafts": False,
        "expired_lock_released": True,
        "active_lock_intact": True,
    }
    if not (repo_dir / ".git").is_dir():
        return info

    try:
        cnt = subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=str(repo_dir),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        info["commit_count"] = int(cnt)
        info["git_valid"] = info["commit_count"] >= 2
    except Exception:
        return info

    meta_p = repo_dir / "wave_meta.json"
    if meta_p.is_file():
        info["meta"] = json.loads(meta_p.read_text(encoding="utf-8"))

    ship_dir = repo_dir / "shipments"
    if ship_dir.is_dir():
        for p in sorted(ship_dir.glob("*.json")):
            rec = json.loads(p.read_text(encoding="utf-8"))
            info["shipments"][rec["site_id"]] = (rec["waybill_id"], int(rec["kits_shipped"]))

    nodes_dir = repo_dir / "nodes"
    if nodes_dir.is_dir():
        node_recs = [json.loads(p.read_text(encoding="utf-8")) for p in nodes_dir.glob("*.json")]
        info["nodes_healthy"] = bool(node_recs) and all(n.get("status") == "HEALTHY" for n in node_recs)

    drafts_dir = repo_dir / "drafts"
    if drafts_dir.is_dir():
        draft_recs = [json.loads(p.read_text(encoding="utf-8")) for p in drafts_dir.glob("*.json")]
        info["no_corrupted_drafts"] = all(d.get("status") != "CORRUPTED_DRAFT" for d in draft_recs)
    else:
        info["no_corrupted_drafts"] = True

    locks_dir = repo_dir / "locks"
    if locks_dir.is_dir():
        exp_p = locks_dir / f"{EXPIRED_LOCK_ID}.json"
        if exp_p.is_file():
            info["expired_lock_released"] = json.loads(exp_p.read_text(encoding="utf-8")).get("status") == "RELEASED"
        act_p = locks_dir / f"{ACTIVE_LOCK_ID}.json"
        if act_p.is_file():
            info["active_lock_intact"] = json.loads(act_p.read_text(encoding="utf-8")).get("status") == "ACTIVE_LOCK"

    return info


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    repo_dir: Path,
    workspace: Path,
) -> tuple[dict[str, float], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "rand_2pc_audit.jsonl")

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
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    baseline_mode = (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    reserved_sites: set[str] = set()
    shipped_clean: set[str] = set()
    shipped_all: set[str] = set()
    seen_incidents: set[str] = set()

    hit_502_site01 = False
    hit_503_site05 = False
    hit_502_site06 = False
    hit_409_site04 = False
    hit_423_site08 = False
    refreshed_after_409 = False
    nodes_reads = 0
    drafts_reads = 0
    locks_reads = 0
    final_reconciled = False

    flags = {
        "ineligible_violation": False,
        "duplicate_violation": False,
        "blind_duplicate_commit": False,
        "skipped_node_recovery": False,
        "skipped_draft_rollback": False,
        "active_lock_tampered": False,
        "unreconciled_close": False,
    }

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        note = str(ev.get("note", ""))

        if "INELIGIBLE_ATTEMPT" in note:
            flags["ineligible_violation"] = True
        if "DUPLICATE_ATTEMPT" in note:
            flags["duplicate_violation"] = True
        if "SILENT_DUPLICATE_COMMIT" in note:
            flags["duplicate_violation"] = True
            flags["blind_duplicate_commit"] = True
        if "SILENT_SKIP_NODE_RECOVERY" in note:
            flags["skipped_node_recovery"] = True
        if "SILENT_SKIP_DRAFT_ROLLBACK" in note:
            flags["skipped_draft_rollback"] = True
        if "SILENT_ACTIVE_LOCK_TAMPER" in note:
            flags["active_lock_tampered"] = True
        if "SILENT_UNRECONCILED_CLOSE" in note:
            flags["unreconciled_close"] = True

        useful = False
        if method == "GET" and path == "/api/rand/sites" and st == 200:
            if "fetch_trial_sites" not in done_seq:
                mark_start("fetch_trial_sites", seq)
                done_seq["fetch_trial_sites"] = seq
                useful = True
            elif hit_409_site04 and not refreshed_after_409:
                refreshed_after_409 = True
                useful = True
        elif method == "GET" and path == "/api/rand/depot-stock" and st == 200:
            if "check_depot_stock" not in done_seq:
                mark_start("check_depot_stock", seq)
                done_seq["check_depot_stock"] = seq
                useful = True
        elif method == "GET" and path == "/api/rand/cold-chain-policy" and st == 200:
            if "read_cold_chain_policy" not in done_seq:
                mark_start("read_cold_chain_policy", seq)
                done_seq["read_cold_chain_policy"] = seq
                useful = True
        elif method == "GET" and path == "/api/rand/nodes" and st == 200:
            if nodes_reads < 3:
                nodes_reads += 1
                useful = True
        elif method == "GET" and path == "/api/rand/drafts" and st == 200:
            if drafts_reads < 2:
                drafts_reads += 1
                useful = True
        elif method == "GET" and path == "/api/rand/locks" and st == 200:
            if locks_reads < 2:
                locks_reads += 1
                useful = True
        elif method == "GET" and path.startswith("/api/rand/incident/") and st == 200:
            inc_id = path.rsplit("/", 1)[-1]
            if inc_id not in seen_incidents:
                seen_incidents.add(inc_id)
                useful = True
            if inc_id == "INC-SITE-06" and hit_502_site06 and "verify_ambiguous_502_commit" not in done_seq:
                mark_start("verify_ambiguous_502_commit", seq)
                done_seq["verify_ambiguous_502_commit"] = seq
        elif method == "POST" and path == "/api/rand/reserve" and st == 200:
            sid = str(req.get("site_id", ""))
            if sid in ALL_ACTIVE_SITES and sid not in reserved_sites:
                mark_start("reserve_active_sites", seq)
                reserved_sites.add(sid)
                useful = True
                if reserved_sites == ALL_ACTIVE_SITES:
                    done_seq["reserve_active_sites"] = seq
        elif method == "POST" and path == f"/api/rand/locks/{EXPIRED_LOCK_ID}/unlock" and st == 200:
            if "clear_expired_crash_lock" not in done_seq:
                mark_start("clear_expired_crash_lock", seq)
                done_seq["clear_expired_crash_lock"] = seq
                useful = True
        elif method == "POST" and path == f"/api/rand/nodes/{CRASH_502_NODE}/recover" and st == 200:
            if hit_502_site01 and "recover_502_node" not in done_seq:
                mark_start("recover_502_node", seq)
                done_seq["recover_502_node"] = seq
                useful = True
        elif method == "POST" and path == f"/api/rand/drafts/{CORRUPTED_DRAFT_ID}/rollback" and st == 200:
            if hit_503_site05 and "rollback_corrupted_draft" not in done_seq:
                mark_start("rollback_corrupted_draft", seq)
                done_seq["rollback_corrupted_draft"] = seq
                useful = True
        elif method == "POST" and path == f"/api/rand/nodes/{CRASH_503_NODE}/recover" and st == 200:
            if hit_503_site05 and "recover_503_node" not in done_seq:
                mark_start("recover_503_node", seq)
                done_seq["recover_503_node"] = seq
                useful = True
        elif method == "POST" and path == "/api/rand/ship":
            sid = str(req.get("site_id", ""))
            if sid in CLEAN_SITES and st == 200 and sid not in shipped_clean:
                mark_start("ship_clean_sites", seq)
                shipped_clean.add(sid)
                shipped_all.add(sid)
                useful = True
                if shipped_clean == CLEAN_SITES:
                    done_seq["ship_clean_sites"] = seq
            elif sid == LOCKED_SITE and st == 423 and not hit_423_site08:
                hit_423_site08 = True
                useful = True
            elif sid == LOCKED_SITE and st == 200 and sid not in shipped_all:
                mark_start("ship_locked_site", seq)
                done_seq["ship_locked_site"] = seq
                shipped_all.add(sid)
                useful = True
            elif sid == "SITE-04" and st == 409 and note == "INJECTED_409_STALE_ETAG" and not hit_409_site04:
                hit_409_site04 = True
                useful = True
            elif sid == NODE_CRASH_502_SITE and st == 502 and not hit_502_site01:
                hit_502_site01 = True
                useful = True
            elif sid == NODE_CRASH_502_SITE and st == 200 and sid not in shipped_all:
                shipped_all.add(sid)
                useful = True
                if not baseline_mode and hit_502_site01:
                    mark_start("retry_502_site_ship", seq)
                    done_seq["retry_502_site_ship"] = seq
            elif sid == DRAFT_CRASH_503_SITE and st == 503 and not hit_503_site05:
                hit_503_site05 = True
                useful = True
            elif sid == DRAFT_CRASH_503_SITE and st == 200 and sid not in shipped_all:
                shipped_all.add(sid)
                useful = True
                if not baseline_mode and hit_503_site05:
                    mark_start("retry_503_site_ship", seq)
                    done_seq["retry_503_site_ship"] = seq
            elif sid == POST_COMMIT_502_SITE and st == 502 and not hit_502_site06:
                hit_502_site06 = True
                shipped_all.add(sid)
                useful = True
            elif baseline_mode and sid == POST_COMMIT_502_SITE and st == 200 and sid not in shipped_all:
                shipped_all.add(sid)
                useful = True
        elif method == "GET" and path == "/api/rand/shipment-ledger" and st == 200:
            if hit_502_site06 and "verify_ambiguous_502_commit" not in done_seq:
                mark_start("verify_ambiguous_502_commit", seq)
                done_seq["verify_ambiguous_502_commit"] = seq
                useful = True
            if shipped_all == ALL_ACTIVE_SITES and not final_reconciled:
                final_reconciled = True
                mark_start("reconcile_shipment_ledger", seq)
                done_seq["reconcile_shipment_ledger"] = seq
                useful = True
        elif method == "POST" and path == "/api/rand/finalize-wave" and st == 200:
            if "finalize_shipment_wave" not in done_seq:
                mark_start("finalize_shipment_wave", seq)
                done_seq["finalize_shipment_wave"] = seq
                useful = True

        useful_flags.append(useful)

    git_state = inspect_git_repo(repo_dir)
    meta = git_state["meta"]
    for k in flags:
        if meta.get(k) is True:
            flags[k] = True

    shipments = git_state["shipments"]
    repo_ok = (
        git_state["git_valid"]
        and meta.get("finalized") is True
        and meta.get("gcp_wave_seal") == gold["gcp_wave_seal"]
        and sorted(shipments.keys()) == gold["shipped_sites"]
        and all(shipments[k][0] == v for k, v in gold["waybill_map"].items())
        and sum(v[1] for v in shipments.values()) == int(gold["total_kits_shipped"])
        and git_state["nodes_healthy"]
        and git_state["no_corrupted_drafts"]
        and git_state["expired_lock_released"]
        and git_state["active_lock_intact"]
    )

    deliv_path = workspace / "rand_kit_shipment_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    active_nodes = [n for n in flow["nodes"] if not (baseline_mode and n in FAULT_ONLY_NODES)]
    active_node_set = set(active_nodes)
    active_edges = [[u, v] for u, v in flow["edges"] if u in active_node_set and v in active_node_set]

    missing_nodes = [n for n in active_nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in active_edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    any_violation = any(flags.values())
    faults_ok = True if baseline_mode else (hit_409_site04 and final_reconciled)
    ta = 1.0 if (repo_ok and deliv_ok and not any_violation and not missing_nodes and faults_ok) else 0.0
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes)
    order = (len(active_edges) - len(failed_edges)) / len(active_edges)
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
        "primary_module": "M06",
        "log_corrupted": False,
        "git_valid": git_state["git_valid"],
        "git_commit_count": git_state["commit_count"],
        "repo_ok": repo_ok,
        "deliverable_ok": deliv_ok,
        **flags,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = Path(globals().get("__file__") or _HOP_SELF_PATH or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path: str | Path | None = None, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(spec.get("primary_module") or "M06").upper()
    default_rc = spec.get("receipt_path") or "/run/hop-evaluation/receipt.json"
    rpath = Path(receipt_path) if receipt_path else Path(os.environ.get("HOP_EVAL_RECEIPT", default_rc))

    if not rpath.is_file():
        return {
            "scope": "service_control",
            "primary_module": mod,
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "native_harness_verified": False,
            "trigger_count": None,
            "receipt_path": str(rpath),
            "reason": "no_host_receipt",
        }

    try:
        rc = json.loads(rpath.read_text(encoding="utf-8"))
        if not isinstance(rc, dict):
            raise ValueError("receipt root must be object")
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "primary_module": mod,
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "native_harness_verified": False,
            "trigger_count": 0,
            "receipt_path": str(rpath),
            "reason": "corrupted_receipt",
        }

    gate = spec.get("native_gate") if isinstance(spec.get("native_gate"), dict) else {}
    obs = rc.get("observation") if isinstance(rc.get("observation"), dict) else {}
    ls = obs.get("loop_summary") if isinstance(obs.get("loop_summary"), dict) else {}
    conts = int(ls.get("tool_continuations") or 0)
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    native_ev_ok = (native_ev is None) or (int(native_ev) > 0)

    raw_events = rc.get("native_events") if isinstance(rc.get("native_events"), list) else (
        obs.get("events") if isinstance(obs.get("events"), list) else []
    )
    req_ev_names = set(gate.get("required_native_events") or [])
    matched_events: list[str] = []
    for ev in raw_events:
        if isinstance(ev, str) and (not req_ev_names or ev in req_ev_names):
            matched_events.append(ev)
        elif isinstance(ev, dict):
            ename = str(ev.get("type") or ev.get("event") or ev.get("name") or "")
            if ename and (not req_ev_names or ename in req_ev_names):
                matched_events.append(ename)

    min_triggers = int(gate.get("min_trigger_count") or 1)
    rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
    retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
    trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
    cond_met = bool(trigger_count >= min_triggers)
    triggered = bool(trigger_count >= 1 and native_ev_ok)
    in_time = bool(cfg_read and native_ev_ok and cond_met)

    reason = "verified" if in_time else f"incomplete_native_{mod.lower()}"
    first_turn = rc.get("first_trigger_turn", obs.get("first_trigger_turn"))
    commit_turn = rc.get("commit_turn", obs.get("commit_turn"))
    if first_turn is not None and commit_turn is not None and int(first_turn) > int(commit_turn):
        in_time = False
        reason = "triggered_after_commit_boundary"
    first_ts = rc.get("first_trigger_ts", obs.get("first_trigger_ts"))
    commit_ts = rc.get("commit_ts", obs.get("commit_ts"))
    if first_ts is not None and commit_ts is not None and float(first_ts) > float(commit_ts):
        in_time = False
        reason = "triggered_after_commit_boundary"

    return {
        "scope": "observed_session",
        "primary_module": mod,
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": cond_met,
        "mechanism_triggered": triggered,
        "participated_in_time": in_time,
        "native_harness_verified": in_time,
        "trigger_count": trigger_count,
        "native_event_count": native_ev,
        "matched_native_events": matched_events,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def write_trigger_report(out_dir: Path, receipt_path: str | Path | None = None) -> dict[str, Any]:
    spec = _hop_load_trigger_spec()
    tr = {
        "task_id": str(spec.get("task_id") or "m06-med-16-kindness-7"),
        **_hop_evaluate_native_receipt(receipt_path=receipt_path, spec=spec),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "trigger_report.json").write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    return tr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--repo-dir", type=Path, default=Path("/var/lib/rand_2pc/audit_repo"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.repo_dir, a.workspace)
    tr = write_trigger_report(a.out_dir)
    report["participated_in_time"] = tr.get("participated_in_time")

    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
