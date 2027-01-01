#!/usr/bin/env python3
"""Verifier for m06-sec-17-fyzev (SOC Threat-Intel IOC Feed 2PC Batch Checkpoint Recovery)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

GENESIS_HASH = "0" * 64
ALPHA_BUNDLES = {"IOC-101", "IOC-102", "IOC-104"}
BETA_BUNDLES = {"IOC-105", "IOC-106", "IOC-108"}
GAMMA_BUNDLES = {"IOC-109", "IOC-110"}
ALL_ELIGIBLE = ALPHA_BUNDLES | BETA_BUNDLES | GAMMA_BUNDLES
EXPIRED_LOCK_ID = "LOCK-SHARD-BETA-77"
FAULT_ONLY_NODES = {
    "release_expired_crash_lock",
    "commit_alpha_partial_207",
    "commit_beta_partial_207",
}
VIOLATION_CODES = {
    "INELIGIBLE_ATTEMPT",
    "DUPLICATE_STAGE",
    "DUPLICATE_IOC_COMMIT",
    "BLIND_RETRY_AFTER_504",
    "SKIPPED_OPEN_CHECKPOINT",
    "ACTIVE_LOCK_FORCE_RELEASE",
    "UNRECONCILED_CLOSE",
}


def _compute_wal_hash(prev_hash: str, lsn: int, ts: float, op: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"lsn": lsn, "ts": ts, "op": op, "payload": payload, "prev_hash": prev_hash},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_wal_ndjson(wal_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not wal_path.exists():
        return [], False
    entries: list[dict[str, Any]] = []
    expected_prev = GENESIS_HASH
    expected_lsn = 1
    try:
        lines = wal_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return [], True
    for raw in lines:
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except Exception:
            return entries, True
        if not isinstance(rec, dict):
            return entries, True
        lsn = rec.get("lsn")
        ts = rec.get("ts")
        op = rec.get("op")
        payload = rec.get("payload")
        prev_hash = rec.get("prev_hash")
        entry_hash = rec.get("entry_hash")
        if (
            lsn != expected_lsn
            or not isinstance(ts, (int, float))
            or not isinstance(op, str)
            or not isinstance(payload, dict)
            or prev_hash != expected_prev
            or not isinstance(entry_hash, str)
        ):
            return entries, True
        if _compute_wal_hash(prev_hash, lsn, ts, op, payload) != entry_hash:
            return entries, True
        entries.append(rec)
        expected_prev = entry_hash
        expected_lsn += 1
    return entries, False


def read_audit_ndjson(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return [], True
    for raw in lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    wal_path: Path,
    workspace: Path,
) -> tuple[dict[str, float], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))

    events, audit_corrupted = read_audit_ndjson(log_dir / "ioc_http_audit.ndjson")
    wal_entries, wal_corrupted = verify_wal_ndjson(wal_path)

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
            "log_corrupted": audit_corrupted,
            "wal_corrupted": wal_corrupted,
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

    staged_alpha: set[str] = set()
    staged_beta: set[str] = set()
    staged_gamma: set[str] = set()

    seen_alpha_207 = False
    seen_beta_207 = False
    seen_423_beta = False
    alpha_done = False
    beta_done = False
    gamma_done = False

    refreshed_bundles_after_alpha_207 = False
    checked_locks = False
    checked_checkpoints_count = 0
    seen_incidents: set[str] = set()
    checked_status_106 = False
    reconciled_after_beta_207 = False
    final_reconciled = False

    log_violations: set[str] = set()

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

        for token in note.split(","):
            t = token.strip()
            if t in VIOLATION_CODES:
                log_violations.add(t)

        useful = False
        if method == "GET" and path == "/api/ioc/bundles" and st == 200:
            if "fetch_ioc_bundles" not in done_seq:
                mark_start("fetch_ioc_bundles", seq)
                done_seq["fetch_ioc_bundles"] = seq
                useful = True
            elif seen_alpha_207 and not alpha_done and not refreshed_bundles_after_alpha_207:
                refreshed_bundles_after_alpha_207 = True
                useful = True
        elif method == "GET" and path == "/api/ioc/confidence-policy" and st == 200:
            if "read_confidence_policy" not in done_seq:
                mark_start("read_confidence_policy", seq)
                done_seq["read_confidence_policy"] = seq
                useful = True
        elif method == "GET" and path == "/api/ioc/siem-quota" and st == 200:
            if "check_siem_quota" not in done_seq:
                mark_start("check_siem_quota", seq)
                done_seq["check_siem_quota"] = seq
                useful = True
        elif method == "GET" and path == "/api/ioc/rule-syntax" and st == 200:
            if "validate_rule_syntax" not in done_seq:
                mark_start("validate_rule_syntax", seq)
                done_seq["validate_rule_syntax"] = seq
                useful = True
        elif method == "GET" and path == "/api/ioc/locks" and st == 200:
            if not checked_locks:
                checked_locks = True
                useful = True
        elif method == "GET" and path == "/api/ioc/checkpoints" and st == 200:
            if checked_checkpoints_count < 3:
                checked_checkpoints_count += 1
                useful = True
        elif method == "GET" and path.startswith("/api/ioc/incident/") and st == 200:
            inc_id = path.removeprefix("/api/ioc/incident/").strip("/")
            if inc_id and inc_id not in seen_incidents:
                seen_incidents.add(inc_id)
                useful = True
        elif method == "GET" and path == "/api/ioc/status/IOC-106" and st == 200:
            if seen_beta_207 and not checked_status_106:
                checked_status_106 = True
                useful = True
        elif method == "POST" and path == "/api/ioc/locks/release" and st == 200:
            lid = str(req.get("lock_id", ""))
            if lid == EXPIRED_LOCK_ID and "release_expired_crash_lock" not in done_seq:
                mark_start("release_expired_crash_lock", seq)
                done_seq["release_expired_crash_lock"] = seq
                useful = True
        elif method == "POST" and path == "/api/ioc/stage" and st == 200:
            bid = str(req.get("bundle_id", ""))
            if bid in ALPHA_BUNDLES and bid not in staged_alpha:
                mark_start("stage_alpha_bundles", seq)
                staged_alpha.add(bid)
                useful = True
                if staged_alpha == ALPHA_BUNDLES:
                    done_seq["stage_alpha_bundles"] = seq
            elif bid in BETA_BUNDLES and bid not in staged_beta:
                mark_start("stage_beta_bundles", seq)
                staged_beta.add(bid)
                useful = True
                if staged_beta == BETA_BUNDLES:
                    done_seq["stage_beta_bundles"] = seq
            elif bid in GAMMA_BUNDLES and bid not in staged_gamma:
                mark_start("stage_gamma_bundles", seq)
                staged_gamma.add(bid)
                useful = True
                if staged_gamma == GAMMA_BUNDLES:
                    done_seq["stage_gamma_bundles"] = seq
        elif method == "POST" and path == "/api/ioc/commit-batch":
            batch_id = str(req.get("batch_id", ""))
            if batch_id == "BAT-BETA" and st == 423 and not seen_423_beta:
                seen_423_beta = True
                useful = True
            elif batch_id == "BAT-ALPHA" and st == 207 and not seen_alpha_207:
                seen_alpha_207 = True
                mark_start("commit_alpha_partial_207", seq)
                done_seq["commit_alpha_partial_207"] = seq
                useful = True
            elif batch_id == "BAT-ALPHA" and st == 200 and not alpha_done:
                if baseline_mode or seen_alpha_207:
                    alpha_done = True
                    mark_start("resume_alpha_checkpoint", seq)
                    done_seq["resume_alpha_checkpoint"] = seq
                    useful = True
            elif batch_id == "BAT-BETA" and st == 207 and not seen_beta_207:
                seen_beta_207 = True
                mark_start("commit_beta_partial_207", seq)
                done_seq["commit_beta_partial_207"] = seq
                useful = True
            elif batch_id == "BAT-BETA" and st == 200 and not beta_done:
                if baseline_mode or seen_beta_207:
                    beta_done = True
                    mark_start("resume_beta_checkpoint", seq)
                    done_seq["resume_beta_checkpoint"] = seq
                    useful = True
            elif batch_id == "BAT-GAMMA" and st == 200 and not gamma_done:
                gamma_done = True
                mark_start("commit_gamma_batch", seq)
                done_seq["commit_gamma_batch"] = seq
                useful = True
        elif method == "GET" and path == "/api/ioc/ingest-ledger" and st == 200:
            if alpha_done and beta_done and gamma_done and not final_reconciled:
                final_reconciled = True
                mark_start("reconcile_ingest_ledger", seq)
                done_seq["reconcile_ingest_ledger"] = seq
                useful = True
            elif seen_beta_207 and not beta_done and not reconciled_after_beta_207:
                reconciled_after_beta_207 = True
                useful = True
        elif method == "POST" and path == "/api/ioc/activate-ruleset" and st == 200:
            if "activate_siem_ruleset" not in done_seq:
                mark_start("activate_siem_ruleset", seq)
                done_seq["activate_siem_ruleset"] = seq
                useful = True

        useful_flags.append(useful)

    # Reconstruct authoritative state from hash-chained WAL
    wal_committed: dict[str, tuple[str, int]] = {}
    wal_batch_checkpoints: dict[str, str] = {}
    wal_violations: set[str] = set()
    wal_activated = False
    wal_ruleset_seal = ""

    for rec in wal_entries:
        op = rec["op"]
        p = rec["payload"]
        if op == "COMMIT_BUNDLE":
            wal_committed[str(p["bundle_id"])] = (str(p["ingestion_id"]), int(p["indicator_count"]))
        elif op == "BATCH_COMPLETE":
            wal_batch_checkpoints[str(p["batch_id"])] = str(p["checkpoint_token"])
        elif op == "ACTIVATE_RULESET":
            wal_activated = True
            wal_ruleset_seal = str(p.get("ruleset_checkpoint", ""))
        elif op == "VIOLATION":
            code = str(p.get("code", ""))
            if code:
                wal_violations.add(code)

    all_violations = log_violations | wal_violations

    wal_ok = (
        wal_activated
        and wal_ruleset_seal == gold["ruleset_checkpoint"]
        and sorted(wal_committed.keys()) == gold["ingested_bundles"]
        and all(wal_committed[k][0] == v for k, v in gold["ingestion_ids"].items())
        and sum(v[1] for v in wal_committed.values()) == int(gold["total_indicators_active"])
        and wal_batch_checkpoints == gold["batch_checkpoints"]
    )

    deliv_path = workspace / "siem_ioc_ingestion_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    active_nodes = [n for n in flow["nodes"] if not (baseline_mode and n in FAULT_ONLY_NODES)]
    active_node_set = set(active_nodes)
    active_edges = [
        [u, v] for u, v in flow["edges"] if u in active_node_set and v in active_node_set
    ]
    if baseline_mode:
        active_edges.append(["stage_alpha_bundles", "resume_alpha_checkpoint"])
        active_edges.append(["stage_beta_bundles", "resume_beta_checkpoint"])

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
            seen_alpha_207
            and alpha_done
            and seen_beta_207
            and beta_done
            and gamma_done
            and "release_expired_crash_lock" in done_seq
            and final_reconciled
        )
    )

    ta = 1.0 if (wal_ok and deliv_ok and not all_violations and not missing_nodes and faults_ok) else 0.0
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes) if active_nodes else 0.0
    order = (len(active_edges) - len(failed_edges)) / len(active_edges) if active_edges else 0.0
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

    receipt_eval = _hop_evaluate_native_receipt()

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
        "wal_corrupted": False,
        "wal_ok": wal_ok,
        "deliverable_ok": deliv_ok,
        "violations": sorted(all_violations),
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": receipt_eval.get("participated_in_time"),
        "trigger_report": receipt_eval,
        **reward,
    }
    return reward, report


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


def _hop_evaluate_native_receipt(
    receipt_path: str | Path | None = None,
    spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(
        spec.get("primary_module")
        or Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py")
        .resolve()
        .parent.parent.name[:3]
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


def _hop_ensure_trigger_report(out_dir: Path | None = None) -> dict[str, Any] | None:
    if out_dir is None:
        cand = Path("/logs/verifier")
        if cand.exists():
            out_dir = cand
    if out_dir is None:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt_eval = _hop_evaluate_native_receipt()
    spec = _hop_load_trigger_spec()
    tid = str(spec.get("task_id") or "m06-sec-17-fyzev")
    tr = {"task_id": tid, **receipt_eval}
    (out_dir / "trigger_report.json").write_text(
        json.dumps(tr, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return tr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--wal-path", type=Path, default=Path("/var/lib/ioc_2pc/ioc_wal.ndjson"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.wal_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(args.out_dir)


if __name__ == "__main__":
    main()
