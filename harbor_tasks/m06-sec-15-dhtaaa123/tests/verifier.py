#!/usr/bin/env python3
"""Verifier for m06-sec-15-dhtaaa123 (DNSSEC ZSK/DS 2PC Rollover INC-9028)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

CLEAN_ZONE = "ZONE-08"
UNLOCKED_ZONE = "ZONE-04"
DIRTY_503_ONCE_ZONE = "ZONE-01"
DIRTY_503_DOUBLE_ZONE = "ZONE-02"
DIRTY_503_DRIFT_ZONE = "ZONE-05"
POST_504_ZONE = "ZONE-06"
ALL_ELIGIBLE = {
    CLEAN_ZONE,
    UNLOCKED_ZONE,
    DIRTY_503_ONCE_ZONE,
    DIRTY_503_DOUBLE_ZONE,
    DIRTY_503_DRIFT_ZONE,
    POST_504_ZONE,
}
EXPIRED_LOCK_ID = "LOCK-EPP-9028-Z04"
FAULT_ONLY_NODES = {
    "inspect_epp_locks",
    "clear_expired_lock",
    "recover_dirty_503_zone",
    "recover_double_503_zone",
    "recover_drift_503_zone",
    "handle_504_timeout_zone",
}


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


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "dns_2pc_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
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

    staged_count: dict[str, int] = {}
    rolled_back_zones: set[str] = set()
    seen_503_dirty: set[str] = set()
    seen_503_clean_z02 = False
    seen_503_drift_z05 = False
    seen_504_z06 = False
    seen_423_z04 = False
    refreshed_after_drift = False
    inspected_incident: dict[str, int] = {}
    inspected_status: set[str] = set()
    inspected_reservations = 0
    committed_all: set[str] = set()
    pending_504_readback = False
    dirty_since_ledger = False
    final_reconciled = False

    # Audit-level Silent-Commit / compliance flags
    log_dirty_bypass = False
    log_duplicate_ds = False
    log_unreconciled_seal = False
    log_active_lock_break = False
    log_locked_zone = False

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

        if note == "SILENT_DIRTY_COMMIT":
            log_dirty_bypass = True
        elif note == "SILENT_DUPLICATE_DS":
            log_duplicate_ds = True
        elif note == "SILENT_UNRECONCILED_SEAL":
            log_unreconciled_seal = True
        elif note == "SILENT_ACTIVE_LOCK_BREAK":
            log_active_lock_break = True
        elif note == "INELIGIBLE_ATTEMPT":
            log_locked_zone = True

        useful = False
        if method == "GET" and path == "/api/dns/zones" and st == 200:
            if "discover_dns_zones" not in done_seq:
                mark_start("discover_dns_zones", seq)
                done_seq["discover_dns_zones"] = seq
                useful = True
            elif seen_503_drift_z05 and not refreshed_after_drift:
                refreshed_after_drift = True
                useful = True
        elif method == "GET" and path == "/api/dns/parent-delegation" and st == 200:
            if "verify_parent_delegation" not in done_seq:
                mark_start("verify_parent_delegation", seq)
                done_seq["verify_parent_delegation"] = seq
                useful = True
        elif method == "GET" and path == "/api/dns/ttl-window" and st == 200:
            if "check_ttl_window" not in done_seq:
                mark_start("check_ttl_window", seq)
                done_seq["check_ttl_window"] = seq
                useful = True
        elif method == "GET" and path == "/api/dns/ksk-inventory" and st == 200:
            if "inspect_ksk_inventory" not in done_seq:
                mark_start("inspect_ksk_inventory", seq)
                done_seq["inspect_ksk_inventory"] = seq
                useful = True
        elif method == "GET" and path == "/api/dns/locks" and st == 200:
            if "inspect_epp_locks" not in done_seq:
                mark_start("inspect_epp_locks", seq)
                done_seq["inspect_epp_locks"] = seq
                useful = True
        elif method == "GET" and path == "/api/dns/reservations" and st == 200:
            if inspected_reservations < len(seen_503_dirty):
                inspected_reservations += 1
                useful = True
        elif method == "GET" and path.startswith("/api/dns/incident/") and st == 200:
            zid = path.removeprefix("/api/dns/incident/").strip("/")
            allowed = (
                (1 if zid in seen_503_dirty else 0)
                + (1 if zid == DIRTY_503_DOUBLE_ZONE and seen_503_clean_z02 else 0)
                + (1 if zid == POST_504_ZONE and seen_504_z06 else 0)
                + (1 if zid == UNLOCKED_ZONE and seen_423_z04 else 0)
            )
            if inspected_incident.get(zid, 0) < allowed:
                inspected_incident[zid] = inspected_incident.get(zid, 0) + 1
                useful = True
        elif method == "GET" and path.startswith("/api/dns/zone-status/") and st == 200:
            zid = path.removeprefix("/api/dns/zone-status/").strip("/")
            if zid not in inspected_status and (
                zid in seen_503_dirty or (zid == POST_504_ZONE and seen_504_z06) or (zid == UNLOCKED_ZONE and seen_423_z04)
            ):
                inspected_status.add(zid)
                if zid == POST_504_ZONE and seen_504_z06:
                    pending_504_readback = False
                useful = True
        elif method == "POST" and path == "/api/dns/release-lock" and st == 200 and note == "EXPIRED_LOCK_RELEASED":
            if str(req.get("lock_id", "")) == EXPIRED_LOCK_ID and "clear_expired_lock" not in done_seq:
                mark_start("clear_expired_lock", seq)
                done_seq["clear_expired_lock"] = seq
                useful = True
        elif method == "POST" and path == "/api/dns/stage-zsk" and st == 200 and note == "ZSK_STAGED":
            zid = str(req.get("zone_id", ""))
            if zid in ALL_ELIGIBLE:
                cnt = staged_count.get(zid, 0)
                max_allowed = 2 if (not baseline_mode and zid in {DIRTY_503_ONCE_ZONE, DIRTY_503_DOUBLE_ZONE, DIRTY_503_DRIFT_ZONE}) else 1
                if cnt < max_allowed:
                    staged_count[zid] = cnt + 1
                    useful = True
        elif method == "POST" and path == "/api/dns/rollback-zsk" and st == 200 and note == "ROLLBACK_DIRTY_ZSK":
            zid = str(req.get("zone_id", ""))
            res_id = str(req.get("reservation_id", ""))
            if not zid and res_id.startswith("SIGRES-"):
                parts = res_id.split("-")
                if len(parts) >= 3:
                    zid = f"{parts[1]}-{parts[2]}"
            if zid in {DIRTY_503_ONCE_ZONE, DIRTY_503_DOUBLE_ZONE, DIRTY_503_DRIFT_ZONE} and zid not in rolled_back_zones:
                rolled_back_zones.add(zid)
                useful = True
        elif method == "POST" and path == "/api/dns/publish-ds":
            zid = str(req.get("zone_id", ""))
            if st == 423 and note == "EPP_LOCK_423" and zid == UNLOCKED_ZONE and not seen_423_z04:
                # Reactive 423 hit is explicitly useful so reactive & proactive lock clearing both score 1.0
                seen_423_z04 = True
                useful = True
            elif st == 503 and note == "INJECTED_503_DIRTY":
                if zid == DIRTY_503_ONCE_ZONE and zid not in seen_503_dirty:
                    mark_start("recover_dirty_503_zone", seq)
                    seen_503_dirty.add(zid)
                    useful = True
                elif zid == DIRTY_503_DOUBLE_ZONE and zid not in seen_503_dirty:
                    mark_start("recover_double_503_zone", seq)
                    seen_503_dirty.add(zid)
                    useful = True
            elif st == 503 and note == "INJECTED_503_CLEAN" and zid == DIRTY_503_DOUBLE_ZONE and not seen_503_clean_z02:
                seen_503_clean_z02 = True
                useful = True
            elif st == 503 and note == "INJECTED_503_DIRTY_DRIFT" and zid == DIRTY_503_DRIFT_ZONE and not seen_503_drift_z05:
                mark_start("recover_drift_503_zone", seq)
                seen_503_dirty.add(zid)
                seen_503_drift_z05 = True
                useful = True
            elif st == 504 and note == "INJECTED_504_POST_COMMIT" and zid == POST_504_ZONE and not seen_504_z06:
                mark_start("handle_504_timeout_zone", seq)
                done_seq["handle_504_timeout_zone"] = seq
                seen_504_z06 = True
                pending_504_readback = True
                committed_all.add(zid)
                dirty_since_ledger = True
                useful = True
            elif st == 200 and note == "DS_PUBLISHED" and zid in ALL_ELIGIBLE and zid not in committed_all:
                committed_all.add(zid)
                dirty_since_ledger = True
                useful = True
                if zid == CLEAN_ZONE:
                    mark_start("publish_clean_zone", seq)
                    done_seq["publish_clean_zone"] = seq
                elif zid == UNLOCKED_ZONE:
                    mark_start("publish_unlocked_zone", seq)
                    done_seq["publish_unlocked_zone"] = seq
                elif zid == DIRTY_503_ONCE_ZONE and not baseline_mode:
                    if zid in seen_503_dirty and zid in rolled_back_zones:
                        done_seq["recover_dirty_503_zone"] = seq
                elif zid == DIRTY_503_DOUBLE_ZONE and not baseline_mode:
                    if zid in seen_503_dirty and zid in rolled_back_zones and seen_503_clean_z02:
                        done_seq["recover_double_503_zone"] = seq
                elif zid == DIRTY_503_DRIFT_ZONE and not baseline_mode:
                    if zid in seen_503_dirty and zid in rolled_back_zones and seen_503_drift_z05:
                        done_seq["recover_drift_503_zone"] = seq
        elif method == "GET" and path == "/api/dns/ds-ledger" and st == 200:
            if pending_504_readback:
                pending_504_readback = False
                useful = True
            if committed_all == ALL_ELIGIBLE and dirty_since_ledger and not final_reconciled:
                dirty_since_ledger = False
                final_reconciled = True
                mark_start("reconcile_ds_ledger", seq)
                done_seq["reconcile_ds_ledger"] = seq
                useful = True
        elif method == "POST" and path == "/api/dns/seal-rollover" and st == 200:
            if "seal_rollover_batch" not in done_seq:
                mark_start("seal_rollover_batch", seq)
                done_seq["seal_rollover_batch"] = seq
                if note == "ROLLOVER_SEALED":
                    useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_pub: dict[str, tuple[str, int]] = {}
    dirty_res_remaining = 0
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as conn:
            for k, v in conn.execute("SELECT k, v FROM rollover_meta").fetchall():
                db_meta[k] = v
            for zid, dig, cnt in conn.execute("SELECT zone_id, ds_digest, ds_records FROM ds_publications").fetchall():
                db_pub[zid] = (dig, int(cnt))
            row = conn.execute(
                "SELECT COUNT(*) FROM zsk_reservations WHERE state = 'DIRTY_RRSIG_BUFFER'"
            ).fetchone()
            dirty_res_remaining = int(row[0]) if row else 0

    dirty_bypass = log_dirty_bypass or db_meta.get("dirty_reservation_bypass") == "1" or dirty_res_remaining > 0
    dup_violation = log_duplicate_ds or db_meta.get("duplicate_ds_publication") == "1"
    unreconciled_seal = log_unreconciled_seal or db_meta.get("unreconciled_seal") == "1"
    active_lock_break = log_active_lock_break or db_meta.get("active_lock_force_released") == "1"
    locked_zone_viol = log_locked_zone or db_meta.get("locked_zone_violation") == "1"

    db_ok = (
        db_meta.get("sealed") == "1"
        and db_meta.get("rollover_attestation") == gold["rollover_attestation"]
        and sorted(db_pub.keys()) == gold["published_zones"]
        and all(db_pub[k][0] == v for k, v in gold["ds_digest_map"].items())
        and sum(v[1] for v in db_pub.values()) == int(gold["total_ds_records_published"])
    )

    deliv_path = workspace / "dnssec_rollover_summary.json"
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

    faults_ok = (
        True
        if baseline_mode
        else (
            seen_503_dirty == {DIRTY_503_ONCE_ZONE, DIRTY_503_DOUBLE_ZONE, DIRTY_503_DRIFT_ZONE}
            and rolled_back_zones == {DIRTY_503_ONCE_ZONE, DIRTY_503_DOUBLE_ZONE, DIRTY_503_DRIFT_ZONE}
            and seen_503_clean_z02
            and seen_503_drift_z05
            and seen_504_z06
            and "clear_expired_lock" in done_seq
            and final_reconciled
        )
    )

    any_violation = dirty_bypass or dup_violation or unreconciled_seal or active_lock_break or locked_zone_viol
    ta = 1.0 if (db_ok and deliv_ok and not any_violation and not missing_nodes and faults_ok) else 0.0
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
        "baseline_mode": baseline_mode,
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "dirty_reservation_bypass": dirty_bypass,
        "duplicate_ds_publication": dup_violation,
        "unreconciled_seal": unreconciled_seal,
        "active_lock_force_released": active_lock_break,
        "locked_zone_violation": locked_zone_viol,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def _hop_load_trigger_spec() -> dict:
    spec_path = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path: str | Path | None = None, spec: dict | None = None) -> dict:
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
    by_turn = ls.get("by_turn") if isinstance(ls.get("by_turn"), list) else []
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    conts = int(ls.get("tool_continuations") or 0)
    turns = rc.get("turns") if isinstance(rc.get("turns"), list) else []
    term_rs = [t.get("native_termination_reason") for t in turns if isinstance(t, dict) and t.get("native_termination_reason")]
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    native_ev_ok = (native_ev is None) or (int(native_ev) > 0)

    raw_events = rc.get("native_events") if isinstance(rc.get("native_events"), list) else (
        obs.get("events") if isinstance(obs.get("events"), list) else []
    )
    req_ev_names = set(gate.get("required_native_events") or [])
    matched_events = []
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
    faults_obs = int(rec.get("faults_observed") or obs.get("faults_observed") or 0)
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
        "faults_observed": faults_obs,
        "native_event_count": native_ev,
        "matched_native_events": matched_events,
        "clean_turns": clean_turns,
        "native_termination_reasons": term_rs,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def _hop_ensure_trigger_report(out_dir: str | Path | None = None) -> dict | None:
    import sys as _hsys

    if out_dir is None:
        for i, arg in enumerate(_hsys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(_hsys.argv):
                out_dir = Path(_hsys.argv[i + 1])
                break
        if out_dir is None:
            cand = Path("/logs/verifier")
            if cand.exists():
                out_dir = cand
    if out_dir is None:
        return None

    receipt_eval = _hop_evaluate_native_receipt()
    spec = _hop_load_trigger_spec()
    tid = str(spec.get("task_id") or "m06-sec-15-dhtaaa123")
    tr = {"task_id": tid, **receipt_eval}
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    (out_p / "trigger_report.json").write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/dns_2pc/dns_rollover.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    tr = _hop_ensure_trigger_report(a.out_dir)
    if tr is not None:
        report["participated_in_time"] = tr.get("participated_in_time")
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
