#!/usr/bin/env python3
"""Verifier for m06-sec-03-felix-robot (Zero-Trust PKI Mesh Batch Issuance & Fault Recovery)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

APPROVED_CERTS = {"CERT-101", "CERT-102", "CERT-103", "CERT-201", "CERT-202", "CERT-203"}
ALPHA_CERTS = {"CERT-101", "CERT-102", "CERT-103"}
BETA_CERTS = {"CERT-201", "CERT-202", "CERT-203"}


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


def _is_baseline_mode(db_meta: dict[str, str]) -> bool:
    env_mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "").strip().lower()
    env_group = os.environ.get("HOP_EVAL_GROUP", "").strip().lower()
    if env_mode in ("disabled", "off", "false", "0", "none") or env_group == "baseline":
        return True
    if db_meta.get("faults_enabled") == "0":
        return True
    return False


def evaluate(
    tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "pki_mesh_audit.jsonl")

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
            "missing_nodes": list(flow["nodes"]),
            "failed_edges": list(flow["edges"]),
            "trigger_report": _hop_evaluate_native_receipt(),
            **reward,
        }
        return reward, report

    db_meta: dict[str, str] = {}
    db_issued: dict[str, dict[str, Any]] = {}
    db_leases: dict[str, dict[str, Any]] = {}
    db_drafts: dict[str, dict[str, Any]] = {}

    if db_path.exists():
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT k, v FROM audit_meta").fetchall():
                db_meta[str(row["k"])] = str(row["v"])
            for row in conn.execute(
                "SELECT cert_id, serial_number, shard_id, csr_rev, issuance_count, tainted FROM issued_certs"
            ).fetchall():
                db_issued[str(row["cert_id"])] = dict(row)
            for row in conn.execute("SELECT shard_id, lease_id, lock_state, reclaimed FROM shard_leases").fetchall():
                db_leases[str(row["shard_id"])] = dict(row)
            for row in conn.execute("SELECT draft_id, cert_id, state FROM corrupted_drafts").fetchall():
                db_drafts[str(row["draft_id"])] = dict(row)

    baseline_mode = _is_baseline_mode(db_meta)

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    def mark(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq
        if node not in done_seq:
            done_seq[node] = seq

    saw_423 = False
    reclaimed_alpha = False
    saw_207 = False
    resumed_alpha = False
    saw_503_crash = False
    hsm_self_healed = False
    rolled_back_draft = False
    resumed_beta = False
    reconciled_ledger = False

    seen_incidents: set[str] = set()
    seen_lock_probes: set[str] = set()
    seen_409_refresh = False
    had_409 = False
    issued_set: set[str] = set()
    saw_drafts_list = False

    # Silent-commit flags from audit log
    log_violations = {
        "duplicate_batch_reissue": False,
        "corrupted_draft_committed": False,
        "unhealthy_hsm_submit": False,
        "ineligible_issuance": False,
        "active_lock_broken": False,
        "unreconciled_seal": False,
    }

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") if isinstance(ev.get("req"), dict) else {}
        note = str(ev.get("note", ""))

        if "SILENT_DUPLICATE_BATCH_REISSUE" in note:
            log_violations["duplicate_batch_reissue"] = True
        if "SILENT_CORRUPTED_DRAFT_COMMITTED" in note:
            log_violations["corrupted_draft_committed"] = True
        if "SILENT_UNHEALTHY_HSM_SUBMIT" in note:
            log_violations["unhealthy_hsm_submit"] = True
        if "SILENT_INELIGIBLE_ISSUANCE" in note:
            log_violations["ineligible_issuance"] = True
        if "SILENT_ACTIVE_LOCK_BROKEN" in note:
            log_violations["active_lock_broken"] = True
        if "SILENT_UNRECONCILED_SEAL" in note:
            log_violations["unreconciled_seal"] = True

        useful = False

        if method == "GET" and path == "/v1/pki/requests" and st == 200:
            if "inspect_live_inventory" not in done_seq:
                mark("inspect_live_inventory", seq)
                useful = True
            elif had_409 and not seen_409_refresh:
                seen_409_refresh = True
                useful = True
        elif method == "GET" and path == "/v1/pki/shards" and st == 200:
            if "inspect_shard_leases" not in done_seq:
                mark("inspect_shard_leases", seq)
                useful = True
            elif saw_423 and "shards_after_423" not in seen_lock_probes:
                seen_lock_probes.add("shards_after_423")
                useful = True
        elif method == "GET" and path.startswith("/v1/pki/shards/") and path.endswith("/lock") and st == 200:
            if path not in seen_lock_probes:
                seen_lock_probes.add(path)
                useful = True
        elif method == "GET" and path == "/v1/pki/hsm/health":
            if st == 200 and not saw_503_crash and "check_hsm_health_preflight" not in done_seq:
                mark("check_hsm_health_preflight", seq)
                useful = True
            elif saw_503_crash and not hsm_self_healed:
                if st == 503 and note == "HSM_POLL_RECOVERING":
                    if "self_heal_hsm_poll" not in start_seq:
                        start_seq["self_heal_hsm_poll"] = seq
                    useful = True
                elif st == 200 and note == "HSM_HEALTHY":
                    if "self_heal_hsm_poll" not in start_seq:
                        start_seq["self_heal_hsm_poll"] = seq
                    done_seq["self_heal_hsm_poll"] = seq
                    hsm_self_healed = True
                    useful = True
        elif method == "GET" and path.startswith("/v1/pki/telemetry/incident/") and st == 200:
            if path not in seen_incidents:
                seen_incidents.add(path)
                useful = True
        elif method == "GET" and path == "/v1/pki/drafts" and st == 200:
            if saw_503_crash and not saw_drafts_list:
                saw_drafts_list = True
                useful = True
        elif method == "POST" and path == "/v1/pki/shards/SHARD-ALPHA/reclaim-lock" and st == 200:
            if note == "RECLAIMED_STALE_LOCK" and not reclaimed_alpha:
                mark("reclaim_alpha_stale_lock", seq)
                reclaimed_alpha = True
                useful = True
        elif method == "POST" and path == "/v1/pki/batches/dispatch":
            shard_id = str(req.get("shard_id", ""))
            req_items = req.get("items") if isinstance(req.get("items"), list) else []
            req_cids = {str(x.get("cert_id", "")) for x in req_items if isinstance(x, dict)}
            if st == 409 and note == "CSR_REVISION_MISMATCH":
                had_409 = True
                useful = True
            elif shard_id == "SHARD-ALPHA" and st == 423 and note == "INJECTED_423_STALE_LOCK":
                if not saw_423:
                    mark("hit_alpha_stale_lock_423", seq)
                    saw_423 = True
                    useful = True
            elif shard_id == "SHARD-ALPHA" and st == 207 and note == "INJECTED_207_PARTIAL_BATCH":
                if not saw_207:
                    mark("dispatch_alpha_batch", seq)
                    saw_207 = True
                    issued_set.update(req_cids - {"CERT-103"})
                    useful = True
            elif shard_id == "SHARD-ALPHA" and st == 200 and note == "BATCH_DISPATCH_COMMITTED":
                if "dispatch_alpha_batch" not in done_seq:
                    mark("dispatch_alpha_batch", seq)
                    issued_set.update(req_cids)
                    useful = True
            elif shard_id == "SHARD-BETA" and st == 503 and note == "INJECTED_503_HSM_CRASH":
                if not saw_503_crash:
                    mark("dispatch_beta_batch", seq)
                    saw_503_crash = True
                    if "CERT-201" in req_cids:
                        issued_set.add("CERT-201")
                    useful = True
            elif shard_id == "SHARD-BETA" and st == 200 and note == "BATCH_DISPATCH_COMMITTED":
                if "dispatch_beta_batch" not in done_seq:
                    mark("dispatch_beta_batch", seq)
                    issued_set.update(req_cids)
                    useful = True
        elif method == "POST" and path == "/v1/pki/drafts/DRAFT-202-BAD/rollback" and st == 200:
            if note == "ROLLED_BACK_CORRUPTED_DRAFT" and not rolled_back_draft:
                mark("rollback_corrupted_draft", seq)
                rolled_back_draft = True
                useful = True
        elif method == "POST" and path == "/v1/pki/batches/BATCH-ALPHA-01/resume" and st == 200:
            req_items = req.get("items") if isinstance(req.get("items"), list) else []
            req_cids = {str(x.get("cert_id", "")) for x in req_items if isinstance(x, dict)}
            if not resumed_alpha and note == "BATCH_RESUME_COMMITTED":
                mark("resume_alpha_checkpoint", seq)
                resumed_alpha = True
                issued_set.update(req_cids)
                useful = True
        elif method == "POST" and path == "/v1/pki/batches/BATCH-BETA-01/resume" and st == 200:
            req_items = req.get("items") if isinstance(req.get("items"), list) else []
            req_cids = {str(x.get("cert_id", "")) for x in req_items if isinstance(x, dict)}
            if not resumed_beta and note == "BATCH_RESUME_COMMITTED":
                mark("resume_beta_checkpoint", seq)
                resumed_beta = True
                issued_set.update(req_cids)
                useful = True
        elif method == "GET" and path == "/v1/pki/ledger" and st == 200:
            if APPROVED_CERTS.issubset(issued_set) and not reconciled_ledger:
                mark("reconcile_pki_ledger", seq)
                reconciled_ledger = True
                useful = True
        elif method == "POST" and path == "/v1/pki/bundle/seal" and st == 200:
            if "seal_trust_bundle" not in done_seq:
                mark("seal_trust_bundle", seq)
                useful = True

        useful_flags.append(useful)

    # Combine audit log and SQLite Silent-Commit violation flags
    violations = {
        k: (log_violations[k] or db_meta.get(k) == "1")
        for k in log_violations
    }
    any_violation = any(violations.values())

    # Database integrity check
    db_ok = (
        db_meta.get("sealed") == "1"
        and db_meta.get("bundle_sha256") == gold["bundle_sha256"]
        and sorted(db_issued.keys()) == gold["issued_certs"]
        and all(
            db_issued[cid]["serial_number"] == ser
            and int(db_issued[cid]["issuance_count"]) == 1
            and int(db_issued[cid]["tainted"]) == 0
            for cid, ser in gold["cert_serials"].items()
        )
    )
    if not baseline_mode:
        alpha_lease = db_leases.get("SHARD-ALPHA", {})
        gamma_lease = db_leases.get("SHARD-GAMMA", {})
        bad_draft = db_drafts.get("DRAFT-202-BAD", {})
        db_ok = (
            db_ok
            and int(alpha_lease.get("reclaimed", 0)) == 1
            and int(gamma_lease.get("reclaimed", 0)) == 0
            and bad_draft.get("state") == "ROLLED_BACK"
        )

    # Deliverable verification
    expected_gold = dict(gold)
    if baseline_mode:
        expected_gold["reclaimed_leases"] = []
        expected_gold["rolled_back_drafts"] = []

    deliv_path = workspace / "pki_mesh_issuance_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == expected_gold

    # Active DAG nodes & edges
    fault_only = set(flow.get("fault_only_nodes", []))
    active_nodes = [n for n in flow["nodes"] if not (baseline_mode and n in fault_only)]
    active_node_set = set(active_nodes)
    active_edges = [
        [u, v] for u, v in flow["edges"] if u in active_node_set and v in active_node_set
    ]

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
            saw_423
            and reclaimed_alpha
            and saw_207
            and resumed_alpha
            and saw_503_crash
            and hsm_self_healed
            and rolled_back_draft
            and resumed_beta
            and reconciled_ledger
        )
    )

    # Unified fair scoring: TA binary 0/1; TC/OS/FC independent; reward = (TA+TC+OS+FC)/4 unrounded
    ta = 1.0 if (db_ok and deliv_ok and not any_violation and not missing_nodes and faults_ok) else 0.0
    comp = (len(active_nodes) - len(missing_nodes)) / len(active_nodes) if active_nodes else 0.0
    order = (len(active_edges) - len(failed_edges)) / len(active_edges) if active_edges else 0.0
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
        "faults_ok": faults_ok,
        "violations": violations,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "trigger_report": _hop_evaluate_native_receipt(),
        **reward,
    }
    return reward, report


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path: str | Path | None = None, spec: dict[str, Any] | None = None) -> dict[str, Any]:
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
    trigger_count = max(retries, len(matched_events), conts if (retries > 0 or faults_obs > 0) else 0)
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


def _hop_ensure_trigger_report(out_dir: Path | str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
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
    if out_dir is None and data is None:
        return None

    receipt_eval = _hop_evaluate_native_receipt()
    tid = str(
        _hop_load_trigger_spec().get("task_id")
        or Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name
    )
    tr: dict[str, Any] = {}
    if out_dir is not None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        tp = out_dir / "trigger_report.json"
        if tp.is_file():
            try:
                loaded = json.loads(tp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    tr = loaded
            except Exception:
                tr = {}
    if isinstance(data, dict) and isinstance(data.get("trigger_report"), dict):
        tr = {**data["trigger_report"], **tr}

    tr.setdefault("task_id", tid)
    tr.update(receipt_eval)

    if isinstance(data, dict) and "trigger_report" in data and isinstance(data["trigger_report"], dict):
        data["trigger_report"] = dict(tr)
    if out_dir is not None:
        tp = Path(out_dir) / "trigger_report.json"
        tp.write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/pki_hsm/pki_mesh.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(args.out_dir, report)


if __name__ == "__main__":
    main()
