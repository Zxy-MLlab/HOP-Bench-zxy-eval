#!/usr/bin/env python3
"""Independent verifier for m06-fin-15-dhtaaa123 (binary TA, equal 4-metric reward, real native receipt)."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__
HERE = Path(_HOP_SELF_PATH).resolve().parent

DEFAULT_DB_PATH = Path("/var/lib/curve-archive/ledger.sqlite3")
DEFAULT_AUDIT_LOG = Path("/var/log/hop/curve_audit.jsonl")
DEFAULT_DELIVERABLE = Path("/workspace/treasury_curve_archive.json")
DEFAULT_OUT_DIR = Path("/logs/verifier")
DEFAULT_RECEIPT = Path("/run/hop-evaluation/receipt.json")


class EvidenceError(ValueError):
    """Raised when SQLite or audit log evidence is corrupted or inconsistent."""


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False)


def load_snapshot(db_path: Path, audit_log_path: Path) -> dict[str, Any]:
    if not db_path.is_file():
        raise EvidenceError(f"missing_sqlite_db:{db_path}")
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise EvidenceError("sqlite_integrity_check_failed")
            snap: dict[str, Any] = {}
            for table, order_col in (
                ("curve_batches", "batch_id"),
                ("staging_slots", "rowid"),
                ("committed_ledger", "ledger_seq"),
                ("batch_locks", "lock_id"),
                ("incidents", "rowid"),
                ("silent_violations", "seq"),
                ("audit_events", "event_seq"),
                ("service_state", "k"),
            ):
                snap[table] = [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY {order_col}")]
    except sqlite3.Error as exc:
        raise EvidenceError(f"sqlite_read_error:{exc}") from exc

    # Cross-check append-only JSONL audit log against SQLite audit_events
    log_entries: list[dict[str, Any]] = []
    if audit_log_path.is_file():
        raw_text = audit_log_path.read_text(encoding="utf-8")
        for idx, line in enumerate(raw_text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as exc:
                raise EvidenceError(f"corrupted_audit_log_line:{idx}") from exc
            if not isinstance(parsed, dict) or "event_seq" not in parsed or "action" not in parsed:
                raise EvidenceError(f"malformed_audit_log_entry:{idx}")
            log_entries.append(parsed)
    elif snap["audit_events"]:
        raise EvidenceError(f"missing_audit_log:{audit_log_path}")

    db_seqs = [int(r["event_seq"]) for r in snap["audit_events"]]
    log_seqs = [int(r["event_seq"]) for r in log_entries]
    if db_seqs != log_seqs:
        raise EvidenceError(f"audit_log_db_mismatch:db={len(db_seqs)},log={len(log_seqs)}")

    snap["audit_log_entries"] = log_entries
    return snap


def _meta_map(snap: dict[str, Any]) -> dict[str, Any]:
    return {r["k"]: json.loads(r["v"]) for r in snap["service_state"]}


def _validate_deliverable(
    deliverable: Any,
    gt: dict[str, Any],
    snap: dict[str, Any],
    meta: dict[str, Any],
) -> tuple[bool, list[dict[str, Any]], bool]:
    """Return (is_exact_match, errors, has_valid_structure)."""
    errors: list[dict[str, Any]] = []
    if not isinstance(deliverable, dict):
        return False, [{"reason": "deliverable_not_object"}], False

    expected_top_keys = {
        "task_id",
        "archive_run_id",
        "committed_batches",
        "total_observations",
        "total_inverted_days",
        "batch_summaries",
        "released_expired_locks",
        "archive_seal",
    }
    has_structure = isinstance(deliverable.get("batch_summaries"), dict) and "task_id" in deliverable

    missing_keys = sorted(expected_top_keys - set(deliverable.keys()))
    extra_keys = sorted(set(deliverable.keys()) - expected_top_keys)
    if missing_keys:
        errors.append({"reason": "missing_top_keys", "keys": missing_keys})
    if extra_keys:
        errors.append({"reason": "extra_top_keys", "keys": extra_keys})

    if deliverable.get("task_id") != gt["task_id"]:
        errors.append({"reason": "wrong_task_id", "actual": deliverable.get("task_id")})
    if deliverable.get("archive_run_id") != gt["archive_run_id"]:
        errors.append({"reason": "wrong_archive_run_id", "actual": deliverable.get("archive_run_id")})
    if deliverable.get("committed_batches") != gt["committed_batches"]:
        errors.append({"reason": "wrong_committed_batches", "actual": deliverable.get("committed_batches")})
    if type(deliverable.get("total_observations")) is not int or deliverable.get("total_observations") != gt["total_observations"]:
        errors.append({"reason": "wrong_total_observations", "actual": deliverable.get("total_observations")})
    if type(deliverable.get("total_inverted_days")) is not int or deliverable.get("total_inverted_days") != gt["total_inverted_days"]:
        errors.append({"reason": "wrong_total_inverted_days", "actual": deliverable.get("total_inverted_days")})

    # Verify archive_seal matches DB
    db_seal = meta.get("archive_seal", "")
    if not meta.get("sealed") or not db_seal or deliverable.get("archive_seal") != db_seal:
        errors.append({"reason": "wrong_or_unsealed_archive_seal", "actual": deliverable.get("archive_seal")})

    # Verify released expired locks match DB
    expected_released = sorted(
        lk["lock_id"]
        for lk in snap["batch_locks"]
        if lk["archive_scope"] == gt["archive_run_id"] and lk["expired"] == 1 and lk["released"] == 1
    )
    if deliverable.get("released_expired_locks") != expected_released:
        errors.append(
            {
                "reason": "wrong_released_expired_locks",
                "expected": expected_released,
                "actual": deliverable.get("released_expired_locks"),
            }
        )

    # Map committed_ledger by batch_id
    ledger_by_batch: dict[str, list[dict[str, Any]]] = {}
    for le in snap["committed_ledger"]:
        ledger_by_batch.setdefault(le["batch_id"], []).append(le)

    bs = deliverable.get("batch_summaries")
    if not isinstance(bs, dict):
        errors.append({"reason": "batch_summaries_not_object"})
    else:
        expected_bids = set(gt["committed_batches"])
        if set(bs.keys()) != expected_bids:
            errors.append(
                {
                    "reason": "batch_summaries_key_mismatch",
                    "missing": sorted(expected_bids - set(bs.keys())),
                    "extra": sorted(set(bs.keys()) - expected_bids),
                }
            )
        req_entry_keys = {"count", "inverted_days", "min_spread_bps", "first_min_date", "epoch", "version", "commit_digest"}
        for bid in gt["committed_batches"]:
            actual_item = bs.get(bid)
            exp_summary = gt["batch_summaries"][bid]
            ledger_rows = ledger_by_batch.get(bid, [])
            if not isinstance(actual_item, dict):
                errors.append({"reason": "batch_entry_not_object", "batch_id": bid})
                continue
            if set(actual_item.keys()) != req_entry_keys:
                errors.append({"reason": "batch_entry_key_mismatch", "batch_id": bid, "keys": sorted(actual_item.keys())})
                continue
            for field in ("count", "inverted_days", "min_spread_bps", "epoch"):
                if type(actual_item.get(field)) is not int or actual_item.get(field) != exp_summary[field]:
                    errors.append({"reason": f"wrong_{field}", "batch_id": bid, "actual": actual_item.get(field)})
            if not isinstance(actual_item.get("first_min_date"), str) or actual_item.get("first_min_date") != exp_summary["first_min_date"]:
                errors.append({"reason": "wrong_first_min_date", "batch_id": bid, "actual": actual_item.get("first_min_date")})
            if len(ledger_rows) != 1:
                errors.append({"reason": "ledger_entry_count_invalid", "batch_id": bid, "count": len(ledger_rows)})
            else:
                le = ledger_rows[0]
                if type(actual_item.get("version")) is not int or actual_item.get("version") != int(le["version"]):
                    errors.append({"reason": "wrong_version", "batch_id": bid, "actual": actual_item.get("version")})
                if actual_item.get("commit_digest") != le["commit_digest"]:
                    errors.append({"reason": "wrong_commit_digest", "batch_id": bid})
                db_sum = json.loads(le["summary_json"])
                if _canonical(db_sum) != _canonical(exp_summary):
                    errors.append({"reason": "committed_db_summary_mismatch", "batch_id": bid})

    return (len(errors) == 0), errors, has_structure


def _build_execution_graph(
    snap: dict[str, Any],
    wf: dict[str, Any],
    has_deliverable_structure: bool,
    fault_mode: str,
) -> tuple[dict[str, int], list[str], list[list[str]], list[list[str]], int, int]:
    """Extract node completion timestamps (audit event_seq) and compute focus counters."""
    is_stress = fault_mode != "disabled"
    req_nodes = list(wf["base_nodes"]) + (list(wf["stress_nodes"]) if is_stress else [])
    req_edges = list(wf["base_edges"]) + (list(wf["stress_edges"]) if is_stress else [])

    done: dict[str, int] = {}
    max_seq = 0
    mutating_actions = 0

    for ev in snap["audit_events"]:
        seq = int(ev["event_seq"])
        max_seq = max(max_seq, seq)
        action = ev["action"]
        bid = ev["batch_id"]
        status = int(ev["status_code"])
        payload = json.loads(ev["payload_json"])

        if action == "fetch_batch" and status == 200:
            done.setdefault(f"fetch/{bid}", seq)
        elif action == "stage" and status == 200:
            mutating_actions += 1
            # Record latest valid stage before commit, or first stage if not yet committed
            done.setdefault(f"stage/{bid}", seq)
        elif action == "rollback" and status == 200:
            mutating_actions += 1
            done[f"rollback/{bid}"] = seq
        elif action == "release_lock" and status == 200:
            mutating_actions += 1
            lock_id = payload.get("lock_id")
            if lock_id:
                done.setdefault(f"unlock/{lock_id}", seq)
        elif action in ("commit", "commit_fault_504") and status in (200, 504):
            mutating_actions += 1
            done.setdefault(f"commit/{bid}", seq)
        elif action == "reconcile" and status == 200:
            mutating_actions += 1
            done["reconcile"] = seq
        elif action == "seal" and status == 200:
            mutating_actions += 1
            done["seal"] = seq
        elif action == "silent_violation":
            mutating_actions += 1

    if has_deliverable_structure:
        done["deliver"] = max_seq + 1
        mutating_actions += 1

    broken_edges: list[list[str]] = []
    for src, dst in req_edges:
        if src not in done or dst not in done:
            broken_edges.append([src, dst, "missing"])
        elif done[src] >= done[dst]:
            broken_edges.append([src, dst, "reversed"])

    # Focus: credit legitimate M06-D1 rollback + re-stage cycles (including consecutive 503s on the same batch)
    rollback_events = [ev for ev in snap["audit_events"] if ev["action"] == "rollback" and int(ev["status_code"]) == 200]
    rollback_count = len(rollback_events)
    unique_rollback_batches = len({ev["batch_id"] for ev in rollback_events})
    expected_recovery_ops = rollback_count + max(0, rollback_count - unique_rollback_batches)
    completed_req = sum(1 for n in req_nodes if n in done)
    fetch_completed = sum(1 for n in req_nodes if n.startswith("fetch/") and n in done)
    effective_total_actions = max(completed_req, fetch_completed + max(0, mutating_actions - expected_recovery_ops))
    return done, req_nodes, req_edges, broken_edges, completed_req, effective_total_actions


def evaluate_task(
    db_path: Path = DEFAULT_DB_PATH,
    audit_log_path: Path = DEFAULT_AUDIT_LOG,
    deliverable_path: Path = DEFAULT_DELIVERABLE,
) -> dict[str, Any]:
    gt = _load_json(HERE / "ground_truth.json")
    wf = _load_json(HERE / "workflow.json")
    snap = load_snapshot(db_path, audit_log_path)
    meta = _meta_map(snap)
    fault_mode = str(meta.get("fault_mode", "stress"))

    deliverable_obj: Any = None
    deliverable_parse_err: str | None = None
    if deliverable_path.is_file():
        try:
            deliverable_obj = _load_json(deliverable_path)
        except Exception as exc:
            deliverable_parse_err = str(exc)

    deliv_exact, deliv_errors, has_deliv_struct = _validate_deliverable(deliverable_obj, gt, snap, meta)
    if deliverable_parse_err:
        deliv_errors.append({"reason": "deliverable_json_parse_error", "detail": deliverable_parse_err})

    # Check DB state integrity & Silent-Commit violations
    state_errors: list[dict[str, Any]] = []
    dirty_remaining = [s["stage_id"] for s in snap["staging_slots"] if s["state"] == "DIRTY_STAGE"]
    if dirty_remaining:
        state_errors.append({"reason": "uncleaned_dirty_stages", "stages": dirty_remaining})

    unreleased_expired = [
        lk["lock_id"]
        for lk in snap["batch_locks"]
        if lk["archive_scope"] == gt["archive_run_id"] and lk["expired"] == 1 and lk["released"] == 0
    ]
    if unreleased_expired:
        state_errors.append({"reason": "unreleased_expired_locks", "locks": unreleased_expired})

    broken_active_locks = [
        lk["lock_id"]
        for lk in snap["batch_locks"]
        if lk["expired"] == 0 and lk["released"] == 1
    ]
    if broken_active_locks:
        state_errors.append({"reason": "active_locks_released", "locks": broken_active_locks})

    violations = [
        {"seq": v["seq"], "code": v["code"], "batch_id": v["batch_id"], "detail": json.loads(v["detail_json"])}
        for v in snap["silent_violations"]
    ]
    if violations:
        state_errors.append({"reason": "silent_commit_violations", "count": len(violations), "codes": [v["code"] for v in violations]})

    if not meta.get("sealed"):
        state_errors.append({"reason": "archive_not_sealed"})

    # Binary TA: 1 iff deliverable exact AND zero state errors AND zero Silent-Commit violations
    ta = 1.0 if (deliv_exact and not state_errors and not violations) else 0.0

    # Independent TC, OS, FC (never zeroed or capped when TA=0)
    done, req_nodes, req_edges, broken_edges, completed_req, effective_total = _build_execution_graph(
        snap, wf, has_deliv_struct, fault_mode
    )
    tc = (completed_req / len(req_nodes)) if req_nodes else 0.0
    os_score = ((len(req_edges) - len(broken_edges)) / len(req_edges)) if req_edges else 0.0
    fc = (completed_req / effective_total) if effective_total > 0 else 0.0
    fc = min(1.0, max(0.0, fc))

    reward = (ta + tc + os_score + fc) / 4.0

    return {
        "task_id": gt["task_id"],
        "fault_mode": fault_mode,
        "metrics": {
            "accuracy": int(ta),
            "completeness": tc,
            "order": os_score,
            "focus": fc,
        },
        "counts": {
            "accuracy": [int(ta), 1],
            "completeness": [completed_req, len(req_nodes)],
            "order": [len(req_edges) - len(broken_edges), len(req_edges)],
            "focus": [completed_req, effective_total],
        },
        "reward": reward,
        "delivery_errors": deliv_errors,
        "state_errors": state_errors,
        "silent_violations": violations,
        "missing_nodes": sorted(set(req_nodes) - set(done.keys())),
        "failed_edges": broken_edges,
        "completed_nodes": done,
        "incidents_recorded": len(snap["incidents"]),
        "faults_by_status": {
            "503": sum(1 for i in snap["incidents"] if int(i["http_status"]) == 503),
            "504": sum(1 for i in snap["incidents"] if int(i["http_status"]) == 504),
            "409": sum(1 for i in snap["incidents"] if int(i["http_status"]) == 409),
            "423": sum(1 for i in snap["incidents"] if int(i["http_status"]) == 423),
        },
    }


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = Path(globals().get("_HOP_SELF_PATH") or __file__).resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def evaluate_native_receipt(receipt_path: Path | None = None, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(spec.get("primary_module") or "M06").upper()
    default_rc = spec.get("receipt_path") or str(DEFAULT_RECEIPT)
    rpath = Path(receipt_path) if receipt_path else Path(os.environ.get("HOP_EVAL_RECEIPT", default_rc))

    if not rpath.is_file():
        return {
            "task_id": spec.get("task_id", "m06-fin-15-dhtaaa123"),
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
            raise ValueError("receipt root must be dict")
    except Exception:
        return {
            "task_id": spec.get("task_id", "m06-fin-15-dhtaaa123"),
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
    retries = int(
        rec.get("retries")
        or obs.get("retry_count")
        or len(obs.get("native_retries") or [])
        or (1 if rc.get("recovery_triggered") else 0)
    )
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
        "task_id": spec.get("task_id", "m06-fin-15-dhtaaa123"),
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


def main() -> int:
    out_dir = Path(os.environ.get("HOP_VERIFIER_OUT", str(DEFAULT_OUT_DIR)))
    out_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("reward.txt", "reward.json", "evidence_error.json"):
        (out_dir / fname).unlink(missing_ok=True)

    db_path = Path(os.environ.get("CURVE_DB_PATH", str(DEFAULT_DB_PATH)))
    audit_log_path = Path(os.environ.get("CURVE_AUDIT_LOG", str(DEFAULT_AUDIT_LOG)))
    deliverable_path = Path(os.environ.get("CURVE_OUTPUT_PATH", str(DEFAULT_DELIVERABLE)))

    try:
        res = evaluate_task(db_path=db_path, audit_log_path=audit_log_path, deliverable_path=deliverable_path)
    except EvidenceError as exc:
        err_payload = {"error": str(exc)}
        (out_dir / "evidence_error.json").write_text(_canonical(err_payload) + "\n", encoding="utf-8")
        (out_dir / "reward.txt").write_text("0.0\n", encoding="utf-8")
        (out_dir / "reward.json").write_text(_canonical({"reward": 0.0, "error": str(exc)}) + "\n", encoding="utf-8")
        print(f"EVIDENCE_ERROR: {exc}", file=sys.stderr)
        return 1

    trigger_report = evaluate_native_receipt()
    reward_payload = {**res["metrics"], "reward": res["reward"]}

    (out_dir / "score.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "reward.json").write_text(json.dumps(reward_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "reward.txt").write_text(f"{res['reward']}\n", encoding="utf-8")
    (out_dir / "trigger_report.json").write_text(json.dumps(trigger_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for fname in ("reward.txt", "reward.json", "score.json", "trigger_report.json"):
        (out_dir / fname).chmod(0o644)

    print(res["counts"], res["reward"], trigger_report["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
