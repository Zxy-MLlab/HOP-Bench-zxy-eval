#!/usr/bin/env python3
"""Binary-Accuracy + DAG + Git-Ledger verifier for m06-fin-07-kindness-7."""

from __future__ import annotations

import argparse
import atexit
import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

BASELINE_SKIP_NODES = {
    "rollback_corrupted_draft",
    "inspect_locks",
    "release_stale_lock",
    "heal_crashed_node",
    "verify_504_commit",
    "refetch_409_item",
}

STALE_LOCK_ID = "LOCK-STALE-707"
ACTIVE_LOCK_ID = "LOCK-ACTIVE-AUDIT"
NODE_ID = "node-east-07"
TIMEOUT_504_ITEM = "CLR-09"
CONFLICT_409_ITEM = "CLR-10"
SEAL_TAG = "seal/CLR-CORR-2026-07"


def _is_baseline(state: dict[str, Any] | None = None) -> bool:
    if state and state.get("fault_mode") == "disabled":
        return True
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "").strip().lower() in ("disabled", "off", "none", "0", "false"):
        return True
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return True
    return False


def load_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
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


def _compute_reconcile_digest(
    batch_id: str,
    settled_items: dict[str, dict[str, int]],
    held_items: list[str],
) -> str:
    canonical = {
        "batch_id": batch_id,
        "held_items": sorted(held_items),
        "settled_items": {k: settled_items[k] for k in sorted(settled_items)},
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _verify_git_repo(repo_dir: Path, expect_revert: bool) -> dict[str, bool]:
    if not (repo_dir / ".git").exists():
        return {"repo_exists": False, "has_seal_tag": False, "has_revert_commit": not expect_revert}
    tag_proc = subprocess.run(
        ["git", "tag", "--list", SEAL_TAG],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    has_tag = tag_proc.returncode == 0 and tag_proc.stdout.strip() == SEAL_TAG
    log_proc = subprocess.run(
        ["git", "log", "--format=%s", "-n", "60"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    subjects = log_proc.stdout.splitlines() if log_proc.returncode == 0 else []
    has_revert = any(s.startswith("Revert ") or s.startswith("rollback:") for s in subjects)
    return {
        "repo_exists": True,
        "has_seal_tag": has_tag,
        "has_revert_commit": True if not expect_revert else has_revert,
    }


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = Path(globals().get("__file__") or _HOP_SELF_PATH or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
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


def assess(
    tests_dir: Path,
    hop_log_dir: Path,
    state_dir: Path,
    workspace: Path,
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    receipt_eval = _hop_evaluate_native_receipt()

    logs, corrupted = load_jsonl(hop_log_dir / "http_audit.jsonl")
    if corrupted:
        return {
            "score": {
                "task_id": flow["task_id"],
                "primary_module": flow["primary_module"],
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "delivered": 0,
                "strict_success": 0,
                "log_corrupted": True,
                "total_http_calls": 0,
                "useful_http_calls": 0,
                "missing_nodes": list(flow["nodes"]),
                "failed_edges": list(flow["edges"]),
            },
            "risk_report": {"task_id": flow["task_id"], "log_corrupted": True},
            "trigger_report": {
                "task_id": flow["task_id"],
                "primary_module": flow["primary_module"],
                "log_corrupted": True,
                **receipt_eval,
            },
        }

    faults, _ = load_jsonl(hop_log_dir / "fault_events.jsonl")

    rp = workspace / "clearing_correction_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    state: dict[str, Any] = {}
    state_file = state_dir / "state.json"
    if state_file.is_file():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    baseline = _is_baseline(state)
    gold_eff = copy.deepcopy(gold)

    if baseline:
        it10 = gold_eff["settled_items"][CONFLICT_409_ITEM]
        old_fee, old_net = it10["fee"], it10["net"]
        new_fee = (it10["gross"] * 10) // 100
        new_net = it10["gross"] - new_fee
        it10["fee_pct"], it10["fee"], it10["net"] = 10, new_fee, new_net
        gold_eff["total_fee"] += new_fee - old_fee
        gold_eff["total_net"] += new_net - old_net
        gold_eff["reverted_drafts"] = []
        gold_eff["released_locks"] = []
        gold_eff["healed_nodes"] = []
        gold_eff["reconcile_digest"] = _compute_reconcile_digest(
            gold_eff["batch_id"], gold_eff["settled_items"], gold_eff["held_items"]
        )
    else:
        corrupted_sha = (state.get("git") or {}).get("corrupted_draft_sha")
        gold_eff["reverted_drafts"] = [corrupted_sha] if corrupted_sha else []

    # Parse HTTP audit log into DAG nodes and focus calls
    first: dict[str, int] = {}
    held_seen: set[str] = set()
    calls: list[dict[str, Any]] = []
    seen_status = False
    seen_423 = False

    for r in logs:
        seq = int(r["seq"])
        m = str(r["method"])
        path = str(r["path"])
        st = int(r["status"])
        useful = False

        if m == "GET" and path == "/api/status" and st == 200:
            if not seen_status:
                seen_status = True
                useful = True
        elif m == "GET" and path == "/api/bulletins" and st == 200:
            if "read_bulletins" not in first:
                first["read_bulletins"] = seq
                useful = True
        elif m == "GET" and path == "/api/git/log" and st == 200:
            if "inspect_git_log" not in first:
                first["inspect_git_log"] = seq
                useful = True
        elif m == "POST" and path == "/api/git/rollback" and st == 200:
            if "rollback_corrupted_draft" not in first:
                first["rollback_corrupted_draft"] = seq
                useful = True
        elif m == "GET" and path == "/api/locks" and st == 200:
            if "inspect_locks" not in first:
                first["inspect_locks"] = seq
                useful = True
        elif m == "POST" and path == f"/api/locks/{STALE_LOCK_ID}/release" and st == 200:
            if "release_stale_lock" not in first:
                first["release_stale_lock"] = seq
                useful = True
        elif m == "POST" and path.startswith("/api/items/") and path.endswith("/hold") and st == 200:
            iid = path.split("/")[3]
            if iid in gold_eff["held_items"] and iid not in held_seen:
                held_seen.add(iid)
                useful = True
            if len(held_seen) == len(gold_eff["held_items"]) and "hold_frozen_items" not in first:
                first["hold_frozen_items"] = seq
        elif m == "POST" and path == f"/api/nodes/{NODE_ID}/heal" and st == 200:
            if "heal_crashed_node" not in first:
                first["heal_crashed_node"] = seq
                useful = True
        elif m == "GET" and path.startswith("/api/incident/") and st == 200:
            useful = True
            inc_ref = path.split("/")[3]
            if inc_ref == "INC-RCPT-504" and "verify_504_commit" not in first:
                first["verify_504_commit"] = seq
        elif m == "GET" and path == f"/api/items/{TIMEOUT_504_ITEM}" and st == 200:
            useful = True
            if "verify_504_commit" not in first:
                first["verify_504_commit"] = seq
        elif m == "GET" and path == f"/api/items/{CONFLICT_409_ITEM}" and st == 200:
            useful = True
            if "refetch_409_item" not in first:
                first["refetch_409_item"] = seq
        elif m == "POST" and path == "/api/settle":
            iid = (r.get("req") or {}).get("item_id")
            err = (r.get("resp") or {}).get("error", "")
            if iid not in gold_eff["held_items"]:
                if st in (200, 502, 503, 504):
                    useful = True
                elif st == 423 and not seen_423:
                    seen_423 = True
                    useful = True
                elif st == 409 and err == "REVISION_CONFLICT":
                    useful = True
        elif m == "POST" and path == "/api/batch/reconcile" and st == 200:
            if "reconcile_batch" not in first:
                first["reconcile_batch"] = seq
                useful = True
        elif m == "POST" and path == "/api/batch/seal" and st == 200:
            if "seal_batch" not in first:
                first["seal_batch"] = seq
                useful = True

        calls.append({"seq": seq, "useful": useful})

    # Verify backend state + Silent-Commit violations + Git audit repo
    violations = state.get("violations") or {}
    no_violations = bool(state) and all(not bool(v) for v in violations.values())
    state_items = state.get("items") or {}
    state_locks = state.get("locks") or {}
    git_state = state.get("git") or {}
    git_check = _verify_git_repo(state_dir / "ledger_repo", expect_revert=(not baseline))

    stale_lock_ok = True if baseline else bool((state_locks.get(STALE_LOCK_ID) or {}).get("released") is True)
    active_lock_ok = bool((state_locks.get(ACTIVE_LOCK_ID) or {}).get("released") is False)
    items_ok = (
        all(
            (state_items.get(h) or {}).get("status") == "HELD"
            and (state_items.get(h) or {}).get("commit_count") == 0
            for h in gold_eff["held_items"]
        )
        and all(
            (state_items.get(iid) or {}).get("status") == "SETTLED"
            and (state_items.get(iid) or {}).get("commit_count") == 1
            and (state_items.get(iid) or {}).get("net") == g["net"]
            and (state_items.get(iid) or {}).get("fee") == g["fee"]
            and (state_items.get(iid) or {}).get("fee_pct") == g["fee_pct"]
            for iid, g in gold_eff["settled_items"].items()
        )
    )
    backend_ok = (
        no_violations
        and items_ok
        and stale_lock_ok
        and active_lock_ok
        and bool(git_state.get("draft_reverted") is True)
        and bool((state.get("node") or {}).get("state") == "ONLINE")
        and bool(state.get("reconciled") is True and state.get("reconcile_dirty") is False)
        and bool(state.get("sealed") is True)
        and git_check["repo_exists"]
        and git_check["has_seal_tag"]
        and git_check["has_revert_commit"]
    )

    rep_valid = isinstance(rep, dict) and rep_err is None
    task_passed = int(not corrupted and rep_valid and backend_ok and rep == gold_eff)

    # Unrounded 4-metric equal-weight scoring: TA is binary 0/1; TC/OS/FC independent
    ta = 1.0 if task_passed == 1 else 0.0
    active_nodes = [n for n in flow["nodes"] if not (baseline and n in BASELINE_SKIP_NODES)]
    node_set = set(active_nodes)
    active_edges = [e for e in flow["edges"] if e[0] in node_set and e[1] in node_set]
    missing = [n for n in active_nodes if n not in first]
    failed = [[a, b] for a, b in active_edges if a not in first or b not in first or first[a] >= first[b]]

    tc = (len(active_nodes) - len(missing)) / len(active_nodes) if active_nodes else 0.0
    os_score = (len(active_edges) - len(failed)) / len(active_edges) if active_edges else 0.0
    fc = (sum(1 for c in calls if c["useful"]) / len(calls)) if calls else 0.0
    reward = (ta + tc + os_score + fc) / 4.0

    acc = ta * 100.0
    comp = tc * 100.0
    order = os_score * 100.0
    focus = fc * 100.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "task_passed": task_passed,
            "accuracy": acc,
            "completeness": comp,
            "order": order,
            "focus": focus,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(rep_valid),
            "strict_success": int(task_passed == 1 and reward == 1.0),
            "log_corrupted": False,
            "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": flow["task_id"],
            "violations": dict(violations),
            "git_check": git_check,
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "faults_injected_count": len(faults),
            "observed_http_faults": {
                "http_423": any(r["status"] == 423 for r in logs),
                "http_502": any(r["status"] == 502 for r in logs),
                "http_503": any(r["status"] == 503 for r in logs),
                "http_504": any(r["status"] == 504 for r in logs),
                "http_409": any(r["status"] == 409 for r in logs),
            },
            **receipt_eval,
        },
    }


def _hop_ensure_trigger_report(out_dir: str | Path | None = None) -> dict[str, Any] | None:
    if out_dir is None:
        for i, arg in enumerate(sys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(sys.argv):
                out_dir = Path(sys.argv[i + 1])
                break
        if out_dir is None and Path("/logs/verifier").exists():
            out_dir = Path("/logs/verifier")
    if out_dir is None:
        return None
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tp = out_dir / "trigger_report.json"
    tr: dict[str, Any] = {}
    if tp.is_file():
        try:
            loaded = json.loads(tp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                tr = loaded
        except Exception:
            tr = {}
    tr.setdefault("task_id", str(_hop_load_trigger_spec().get("task_id") or "m06-fin-07-kindness-7"))
    tr.update(_hop_evaluate_native_receipt())
    tp.write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


atexit.register(_hop_ensure_trigger_report)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    result = assess(args.tests_dir, args.hop_log_dir, args.state_dir, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ]:
        (args.out_dir / fn).write_text(json.dumps(result[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{result['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
