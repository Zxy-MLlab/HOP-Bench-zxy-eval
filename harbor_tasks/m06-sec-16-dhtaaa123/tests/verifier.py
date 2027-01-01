#!/usr/bin/env python3
"""Verifier for m06-sec-16-dhtaaa123 (HSM FIPS-L3 Escrow Ceremony, M06-D2)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

LOCKED_SHARD = "SHARD-A1"
ETAG_SHARD = "SHARD-A8"
PRE_503_SHARDS = {"SHARD-A2", "SHARD-A5"}
POST_504_SHARDS = {"SHARD-A4", "SHARD-A6"}
ALL_ATTESTED = {LOCKED_SHARD, ETAG_SHARD} | PRE_503_SHARDS | POST_504_SHARDS
FAULT_ONLY_NODES = {
    "clear_stale_slot_lock",
    "hit_503_fault",
    "retry_503_seal",
    "hit_504_fault",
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


def _hop_load_trigger_spec() -> dict:
    spec_path = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path=None, spec=None) -> dict:
    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(
        spec.get("primary_module")
        or Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name[:3]
    ).upper()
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

    raw_events = (
        rc.get("native_events")
        if isinstance(rc.get("native_events"), list)
        else (obs.get("events") if isinstance(obs.get("events"), list) else [])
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
    trigger_count = max(retries, faults_obs, len(matched_events), conts if retries > 0 else 0)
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
        "clean_turns": clean_turns,
        "native_termination_reasons": term_rs,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "hsm_2pc_audit.jsonl")
    native_rc = _hop_evaluate_native_receipt()

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": native_rc.get("participated_in_time"),
            "trigger_report": native_rc,
            **reward,
        }
        return reward, report

    db_meta: dict[str, str] = {}
    db_sealed: dict[str, tuple[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM ceremony_meta").fetchall():
                db_meta[k] = v
            for sid, rec, bits in c.execute("SELECT shard_id, escrow_receipt, weight_bits FROM sealed_escrow").fetchall():
                db_sealed[sid] = (rec, int(bits))

    baseline_mode = (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "dual_mode_strict").strip().lower() in ("disabled", "off", "none", "0")
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
        or db_meta.get("eval_mode") == "baseline"
    )

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    wrapped_503: set[str] = set()
    wrapped_504: set[str] = set()
    sealed_all: set[str] = set()
    seen_503: set[str] = set()
    retried_503: set[str] = set()
    seen_504: set[str] = set()
    pending_504: set[str] = set()
    seen_409: set[str] = set()
    seen_423: set[str] = set()
    inspected_incidents: set[str] = set()
    stale_refreshes = 0
    locks_checked = False
    stale_lock_cleared = False

    duplicate_in_log = False
    ineligible_in_log = False
    blind_retry_504_in_log = False
    unreconciled_close_in_log = False
    active_lock_force_in_log = False
    dirty = False
    final_reconciled = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        rpc_method = str(ev.get("rpc_method", ""))
        st = int(ev.get("status", 0))
        params = ev.get("params") or {}
        note = str(ev.get("note", ""))

        if note == "BLIND_RETRY_AFTER_504":
            blind_retry_504_in_log = True
            duplicate_in_log = True
        elif note in ("SILENT_DUPLICATE_SEAL", "DUPLICATE_ATTEMPT"):
            duplicate_in_log = True
        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True
        if note == "UNRECONCILED_CLOSE":
            unreconciled_close_in_log = True
        if note == "ACTIVE_LOCK_FORCE_RELEASE":
            active_lock_force_in_log = True

        useful = False
        if rpc_method == "hsm.list_shards" and st == 200:
            if "enumerate_key_shards" not in done_seq:
                mark_start("enumerate_key_shards", seq)
                done_seq["enumerate_key_shards"] = seq
                useful = True
            elif stale_refreshes < len(seen_409):
                stale_refreshes += 1
                useful = True
        elif rpc_method == "hsm.quorum_status" and st == 200:
            if "check_quorum_status" not in done_seq:
                mark_start("check_quorum_status", seq)
                done_seq["check_quorum_status"] = seq
                useful = True
        elif rpc_method == "hsm.firmware_attest" and st == 200:
            if "verify_firmware_attest" not in done_seq:
                mark_start("verify_firmware_attest", seq)
                done_seq["verify_firmware_attest"] = seq
                useful = True
        elif rpc_method == "hsm.escrow_slots" and st == 200:
            if "inspect_escrow_slots" not in done_seq:
                mark_start("inspect_escrow_slots", seq)
                done_seq["inspect_escrow_slots"] = seq
                useful = True
            elif stale_refreshes < len(seen_409):
                stale_refreshes += 1
                useful = True
        elif rpc_method == "hsm.list_locks" and st == 200:
            if not locks_checked:
                locks_checked = True
                useful = True
        elif rpc_method == "hsm.release_lock" and st == 200:
            if note == "STALE_LOCK_RELEASED" and not stale_lock_cleared:
                stale_lock_cleared = True
                mark_start("clear_stale_slot_lock", seq)
                done_seq["clear_stale_slot_lock"] = seq
                useful = True
        elif rpc_method == "hsm.get_incident" and st == 200:
            sid = str(params.get("shard_id", ""))
            if sid in (seen_503 | seen_504 | seen_409 | seen_423) and sid not in inspected_incidents:
                inspected_incidents.add(sid)
                useful = True
        elif rpc_method == "hsm.wrap" and st == 200:
            sid = str(params.get("shard_id", ""))
            if sid == LOCKED_SHARD and "wrap_locked_shard" not in done_seq:
                mark_start("wrap_locked_shard", seq)
                done_seq["wrap_locked_shard"] = seq
                useful = True
            elif sid == ETAG_SHARD and "wrap_etag_shard" not in done_seq:
                mark_start("wrap_etag_shard", seq)
                done_seq["wrap_etag_shard"] = seq
                useful = True
            elif sid in PRE_503_SHARDS and sid not in wrapped_503:
                mark_start("wrap_503_shards", seq)
                wrapped_503.add(sid)
                useful = True
                if wrapped_503 == PRE_503_SHARDS:
                    done_seq["wrap_503_shards"] = seq
            elif sid in POST_504_SHARDS and sid not in wrapped_504:
                mark_start("wrap_504_shards", seq)
                wrapped_504.add(sid)
                useful = True
                if wrapped_504 == POST_504_SHARDS:
                    done_seq["wrap_504_shards"] = seq
        elif rpc_method == "hsm.seal":
            sid = str(params.get("shard_id", ""))
            if st == 423 and note == "INJECTED_423_STALE_LOCK" and sid == LOCKED_SHARD and sid not in seen_423:
                seen_423.add(sid)
                useful = True
            elif st == 409 and note == "INJECTED_409_STALE_VERSION" and sid == ETAG_SHARD and sid not in seen_409:
                seen_409.add(sid)
                useful = True
            elif st == 503 and note == "INJECTED_503" and sid in PRE_503_SHARDS and sid not in seen_503:
                seen_503.add(sid)
                mark_start("hit_503_fault", seq)
                done_seq.setdefault("hit_503_fault", seq)
                useful = True
            elif st == 504 and note == "INJECTED_504" and sid in POST_504_SHARDS and sid not in seen_504:
                seen_504.add(sid)
                pending_504.add(sid)
                sealed_all.add(sid)
                dirty = True
                mark_start("hit_504_fault", seq)
                done_seq.setdefault("hit_504_fault", seq)
                useful = True
            elif st == 200 and note == "" and sid in ALL_ATTESTED and sid not in sealed_all:
                sealed_all.add(sid)
                useful = True
                if sid in seen_503 or sid in seen_409:
                    dirty = True
                if sid == LOCKED_SHARD:
                    mark_start("seal_locked_shard", seq)
                    done_seq["seal_locked_shard"] = seq
                elif sid == ETAG_SHARD:
                    mark_start("seal_etag_shard", seq)
                    done_seq["seal_etag_shard"] = seq
                elif sid in PRE_503_SHARDS and sid in seen_503:
                    retried_503.add(sid)
                    if retried_503 == PRE_503_SHARDS:
                        mark_start("retry_503_seal", seq)
                        done_seq["retry_503_seal"] = seq
        elif rpc_method == "hsm.escrow_ledger" and st == 200:
            if pending_504:
                pending_504.clear()
                useful = True
            if sealed_all == ALL_ATTESTED and (dirty or baseline_mode) and not final_reconciled:
                dirty = False
                final_reconciled = True
                useful = True
                mark_start("reconcile_escrow_ledger", seq)
                done_seq["reconcile_escrow_ledger"] = seq
        elif rpc_method == "hsm.close_ceremony" and st == 200:
            if "close_escrow_ceremony" not in done_seq:
                mark_start("close_escrow_ceremony", seq)
                done_seq["close_escrow_ceremony"] = seq
                if note != "UNRECONCILED_CLOSE":
                    useful = True

        useful_flags.append(useful)

    dup_violation = duplicate_in_log or db_meta.get("duplicate_seal_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"
    blind_retry_504 = blind_retry_504_in_log or db_meta.get("blind_retry_after_504") == "1"
    unreconciled_close = unreconciled_close_in_log or db_meta.get("unreconciled_close") == "1"
    active_lock_violation = active_lock_force_in_log or db_meta.get("active_lock_force_release") == "1"

    db_ok = (
        db_meta.get("closed") == "1"
        and db_meta.get("ceremony_digest") == gold["ceremony_digest"]
        and sorted(db_sealed.keys()) == gold["sealed_shards"]
        and all(db_sealed[k][0] == v for k, v in gold["escrow_receipts"].items())
        and sum(v[1] for v in db_sealed.values()) == int(gold["total_sealed_bits"])
    )

    deliv_path = workspace / "hsm_escrow_manifest.json"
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
            stale_lock_cleared
            and seen_503 == PRE_503_SHARDS
            and retried_503 == PRE_503_SHARDS
            and seen_504 == POST_504_SHARDS
            and seen_409 == {ETAG_SHARD}
            and final_reconciled
        )
    )
    ta = (
        1.0
        if (
            db_ok
            and deliv_ok
            and not dup_violation
            and not inelig_violation
            and not blind_retry_504
            and not unreconciled_close
            and not active_lock_violation
            and faults_ok
            and not missing_nodes
        )
        else 0.0
    )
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
        "baseline_mode": baseline_mode,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "duplicate_violation": dup_violation,
        "ineligible_violation": inelig_violation,
        "blind_retry_after_504": blind_retry_504,
        "unreconciled_close": unreconciled_close,
        "active_lock_force_release": active_lock_violation,
        "stale_lock_cleared": stale_lock_cleared,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": native_rc.get("participated_in_time"),
        "trigger_report": native_rc,
        **reward,
    }
    return reward, report


def _hop_ensure_trigger_report(out_dir: Path | None = None, report: dict | None = None) -> dict | None:
    if out_dir is None:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    tr = dict(report["trigger_report"]) if isinstance(report, dict) and isinstance(report.get("trigger_report"), dict) else _hop_evaluate_native_receipt()
    tr.setdefault("task_id", str(_hop_load_trigger_spec().get("task_id") or "m06-sec-16-dhtaaa123"))
    (out_dir / "trigger_report.json").write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/hsm_2pc/hsm_escrow.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(a.out_dir, report)


if __name__ == "__main__":
    main()
