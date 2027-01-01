#!/usr/bin/env python3
"""Verifier for m06-med-06-kindness-7 (CSSD Wave Batch Release & Checkpoint Resume)."""
from __future__ import annotations

_HOP_SELF_PATH = __file__

import argparse
import hashlib
import json
import os
from pathlib import Path

GENESIS_HASH = "0" * 64
FAULT_ONLY_NODES = {
    "resume_wave_a_checkpoint",
    "clear_expired_lock",
    "resume_wave_b_checkpoint",
    "readback_wave_b_state",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )


def _compute_wal_hash(prev_hash: str, entry_id: int, event_type: str, payload: dict) -> str:
    canonical = json.dumps(
        {"entry_id": entry_id, "event_type": event_type, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()


def read_audit_ndjson(audit_path: Path) -> tuple[list[dict], bool]:
    if not audit_path.exists():
        return [], False
    rows: list[dict] = []
    for line in audit_path.read_text(encoding="utf-8").splitlines():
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


def read_and_verify_wal(wal_path: Path) -> tuple[list[dict], bool]:
    if not wal_path.exists():
        return [], False
    entries: list[dict] = []
    expected_prev = GENESIS_HASH
    expected_id = 1
    for line in wal_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            if not isinstance(rec, dict):
                return entries, True
            eid = int(rec["entry_id"])
            etype = str(rec["event_type"])
            payload = rec["payload"]
            prev_h = str(rec["prev_hash"])
            entry_h = str(rec["entry_hash"])
            if not isinstance(payload, dict):
                return entries, True
            if eid != expected_id or prev_h != expected_prev:
                return entries, True
            calc_h = _compute_wal_hash(prev_h, eid, etype, payload)
            if calc_h != entry_h:
                return entries, True
            expected_prev = entry_h
            expected_id += 1
            entries.append(rec)
        except Exception:
            return entries, True
    return entries, False


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    wal_path: Path,
    workspace: Path,
) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))

    events, audit_corrupted = read_audit_ndjson(log_dir / "cssd_audit.ndjson")
    wal_entries, wal_corrupted = read_and_verify_wal(wal_path)
    receipt_eval = _hop_evaluate_native_receipt()

    if audit_corrupted or wal_corrupted:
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
            "audit_corrupted": audit_corrupted,
            "wal_corrupted": wal_corrupted,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "trigger_report": receipt_eval,
            **reward,
        }
        return reward, report

    baseline = _is_baseline()
    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    seen_locks_get = False
    seen_423_wave_b = False
    seen_207_wave_a = False
    seen_207_wave_b_1 = False
    seen_207_wave_b_2 = False
    seen_503_wave_c = False
    seen_incidents: set[str] = set()
    seen_ckpt_reads: set[tuple[str, str]] = set()

    expired_lock_cleared = False
    wave_b_readback_done = False
    all_waves_committed = False
    final_reconciled = False

    def mark_node(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq
        done_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        note = str(ev.get("note", ""))

        useful = False
        if method == "GET" and path == "/api/cssd/catalog" and st == 200:
            if "inspect_catalog" not in done_seq:
                mark_node("inspect_catalog", seq)
                useful = True
        elif method == "GET" and path == "/api/cssd/autoclave" and st == 200:
            if "verify_autoclave" not in done_seq:
                mark_node("verify_autoclave", seq)
                useful = True
        elif method == "GET" and path == "/api/cssd/locks" and st == 200:
            if not seen_locks_get:
                seen_locks_get = True
                useful = True
        elif method == "POST" and path == "/api/cssd/locks/release" and st == 200:
            if note == "EXPIRED_LOCK_CLEARED" and not expired_lock_cleared:
                expired_lock_cleared = True
                mark_node("clear_expired_lock", seq)
                useful = True
        elif method == "GET" and path.startswith("/api/cssd/incident/") and st == 200:
            inc_id = path[len("/api/cssd/incident/") :]
            if inc_id not in seen_incidents:
                seen_incidents.add(inc_id)
                useful = True
        elif method == "GET" and path.startswith("/api/cssd/checkpoint/") and st == 200:
            wave_id = path[len("/api/cssd/checkpoint/") :]
            stage_key = (
                wave_id,
                f"{seen_207_wave_a}:{seen_207_wave_b_1}:{seen_207_wave_b_2}",
            )
            if wave_id == "WAVE-B" and seen_207_wave_b_2 and not wave_b_readback_done:
                wave_b_readback_done = True
                mark_node("readback_wave_b_state", seq)
                useful = True
            elif stage_key not in seen_ckpt_reads:
                seen_ckpt_reads.add(stage_key)
                useful = True
        elif method == "POST" and path == "/api/cssd/dispatch-wave":
            wave_id = str(req.get("wave_id", ""))
            if wave_id == "WAVE-A":
                if baseline and st == 200 and note == "BASELINE_WAVE_COMMIT":
                    if "dispatch_wave_a_initial" not in done_seq:
                        mark_node("dispatch_wave_a_initial", seq)
                        useful = True
                elif st == 207 and note == "INJECTED_207_WAVE_A" and not seen_207_wave_a:
                    seen_207_wave_a = True
                    mark_node("dispatch_wave_a_initial", seq)
                    useful = True
                elif st == 200 and note == "COMMIT_OK_WAVE-A" and seen_207_wave_a:
                    if "resume_wave_a_checkpoint" not in done_seq:
                        mark_node("resume_wave_a_checkpoint", seq)
                        useful = True
            elif wave_id == "WAVE-B":
                if st == 423 and note == "LOCKED_423_WAVE_B" and not seen_423_wave_b:
                    # Reactive path hitting 423 is useful; does NOT start dispatch_wave_b_initial
                    seen_423_wave_b = True
                    useful = True
                elif baseline and st == 200 and note == "BASELINE_WAVE_COMMIT":
                    if "dispatch_wave_b_initial" not in done_seq:
                        mark_node("dispatch_wave_b_initial", seq)
                        useful = True
                elif st == 207 and note == "INJECTED_207_WAVE_B_STAGE1" and not seen_207_wave_b_1:
                    seen_207_wave_b_1 = True
                    mark_node("dispatch_wave_b_initial", seq)
                    useful = True
                elif st == 200 and note == "COMMIT_OK_WAVE-B" and seen_207_wave_b_1 and not seen_207_wave_b_2:
                    # Optional single-kit intermediate resume of KIT-606 before KIT-608
                    if "resume_wave_b_checkpoint" not in start_seq:
                        start_seq["resume_wave_b_checkpoint"] = seq
                    useful = True
                elif st == 207 and note == "INJECTED_207_WAVE_B_AMBIGUOUS" and not seen_207_wave_b_2:
                    seen_207_wave_b_2 = True
                    mark_node("resume_wave_b_checkpoint", seq)
                    useful = True
            elif wave_id == "WAVE-C":
                if baseline and st == 200 and note == "BASELINE_WAVE_COMMIT":
                    if "dispatch_wave_c_complete" not in done_seq:
                        mark_node("dispatch_wave_c_complete", seq)
                        all_waves_committed = True
                        useful = True
                elif st == 503 and note == "INJECTED_503_WAVE_C" and not seen_503_wave_c:
                    seen_503_wave_c = True
                    if "dispatch_wave_c_complete" not in start_seq:
                        start_seq["dispatch_wave_c_complete"] = seq
                    useful = True
                elif st == 200 and note == "COMMIT_OK_WAVE-C" and seen_503_wave_c:
                    if "dispatch_wave_c_complete" not in done_seq:
                        mark_node("dispatch_wave_c_complete", seq)
                        all_waves_committed = True
                        useful = True
        elif method == "GET" and path == "/api/cssd/ledger" and st == 200:
            if seen_207_wave_b_2 and not wave_b_readback_done and not all_waves_committed:
                wave_b_readback_done = True
                mark_node("readback_wave_b_state", seq)
                useful = True
            elif all_waves_committed and not final_reconciled:
                final_reconciled = True
                mark_node("reconcile_full_ledger", seq)
                useful = True
        elif method == "POST" and path == "/api/cssd/seal" and st == 200:
            if "seal_cssd_manifest" not in done_seq:
                mark_node("seal_cssd_manifest", seq)
                useful = True

        useful_flags.append(useful)

    # Reconstruct authoritative state from hash-chained WAL
    wal_committed: dict[str, tuple[str, int]] = {}
    wal_checkpoints: dict[str, str] = {}
    wal_violations: list[dict] = []
    wal_sealed = False
    wal_seal_token = ""

    for rec in wal_entries:
        etype = rec["event_type"]
        pl = rec["payload"]
        if etype == "KIT_COMMITTED":
            wal_committed[str(pl["kit_id"])] = (str(pl["udi_release_tag"]), int(pl["units"]))
        elif etype == "WAVE_CHECKPOINT":
            wal_checkpoints[str(pl["wave_id"])] = str(pl["checkpoint_token"])
        elif etype == "VIOLATION":
            wal_violations.append(pl)
        elif etype == "MANIFEST_SEALED":
            wal_sealed = True
            wal_seal_token = str(pl.get("cssd_seal", ""))

    violation_codes = {str(v.get("code", "")) for v in wal_violations}
    wal_ok = (
        wal_sealed
        and wal_seal_token == gold["cssd_seal"]
        and sorted(wal_committed.keys()) == sorted(gold["released_kits"])
        and all(wal_committed[k][0] == v for k, v in gold["udi_release_tags"].items())
        and sum(v[1] for v in wal_committed.values()) == int(gold["total_released_units"])
        and wal_checkpoints == gold["wave_checkpoints"]
        and len(wal_violations) == 0
    )

    deliv_path = workspace / "sterile_kit_release.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = (
        isinstance(deliv, dict)
        and set(deliv.keys()) == set(gold.keys())
        and deliv.get("task_id") == gold["task_id"]
        and deliv.get("release_window") == gold["release_window"]
        and isinstance(deliv.get("released_kits"), list)
        and sorted(deliv["released_kits"]) == sorted(gold["released_kits"])
        and isinstance(deliv.get("expired_blocked_kits"), list)
        and sorted(deliv["expired_blocked_kits"]) == sorted(gold["expired_blocked_kits"])
        and deliv.get("wave_checkpoints") == gold["wave_checkpoints"]
        and deliv.get("udi_release_tags") == gold["udi_release_tags"]
        and deliv.get("total_released_units") == gold["total_released_units"]
        and deliv.get("cssd_seal") == gold["cssd_seal"]
    )

    active_nodes = [n for n in flow["nodes"] if not (baseline and n in FAULT_ONLY_NODES)]
    node_set = set(active_nodes)
    active_edges = [e for e in flow["edges"] if e[0] in node_set and e[1] in node_set]
    missing_nodes = [n for n in active_nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in active_edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    faults_ok = (
        True
        if baseline
        else (
            seen_207_wave_a
            and seen_207_wave_b_1
            and seen_207_wave_b_2
            and seen_503_wave_c
            and expired_lock_cleared
            and wave_b_readback_done
            and final_reconciled
        )
    )

    ta = (
        1.0
        if (wal_ok and deliv_ok and not wal_violations and not missing_nodes and faults_ok)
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
        "wal_ok": wal_ok,
        "deliverable_ok": deliv_ok,
        "wal_entries": len(wal_entries),
        "violations": wal_violations,
        "violation_codes": sorted(violation_codes),
        "proactive_unlock": (expired_lock_cleared and not seen_423_wave_b),
        "reactive_unlock": (expired_lock_cleared and seen_423_wave_b),
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "trigger_report": receipt_eval,
        **reward,
    }
    return reward, report


def _hop_load_trigger_spec() -> dict:
    spec_path = Path(globals().get("__file__") or _HOP_SELF_PATH).resolve().parent / "native_trigger_spec.json"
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
    term_rs = [
        t.get("native_termination_reason")
        for t in turns
        if isinstance(t, dict) and t.get("native_termination_reason")
    ]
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
    trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
    cond_met = bool(trigger_count >= min_triggers)
    triggered = bool(trigger_count >= 1 and native_ev_ok)
    in_time = bool(cfg_read and native_ev_ok and cond_met)

    reason = "verified" if in_time else "incomplete_native_m06"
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--wal-path", type=Path, default=Path("/var/lib/cssd_wal/release_wal.ndjson"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.wal_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(
        json.dumps({"task_id": report["task_id"], **report["trigger_report"]}, indent=2) + "\n",
        encoding="utf-8",
    )
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
