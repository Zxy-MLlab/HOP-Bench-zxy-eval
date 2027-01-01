#!/usr/bin/env python3
"""Verifier for m06-sec-14-realxuzijun (CRQ-9027 M06-D5 transient crash self-heal)."""
from __future__ import annotations

_HOP_SELF_PATH = __file__

import argparse
import json
import os
from pathlib import Path
import subprocess

CLEAN_STAGE_IDS = {"CHG-01", "CHG-05", "CHG-07"}
LOCKED_STAGE_ID = "CHG-04"
CORRUPT_DRAFT_IDS = {"CHG-02", "CHG-08"}
ALL_ELIGIBLE = CLEAN_STAGE_IDS | {LOCKED_STAGE_ID} | CORRUPT_DRAFT_IDS
EXPECTED_HEAL_NODES = {"node-us-west", "node-us-east", "node-ap-south", "node-eu-central"}
FAULT_ONLY_NODES = {
    "release_expired_lock",
    "rollback_chg02_draft",
    "rollback_chg08_draft",
    "heal_crashed_nodes",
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


def verify_git_repo(repo_dir: Path, gold: dict, baseline_mode: bool) -> dict:
    res = {
        "repo_exists": False,
        "seal_tag_present": False,
        "committed_files_ok": False,
        "rollbacks_in_git_log": baseline_mode,
        "ok": False,
    }
    if not (repo_dir / ".git").exists():
        return res
    res["repo_exists"] = True
    try:
        tags = subprocess.run(
            ["git", "tag", "-l", gold["git_seal_tag"]],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip().splitlines()
        res["seal_tag_present"] = gold["git_seal_tag"] in tags

        committed_dir = repo_dir / "committed"
        all_files_ok = True
        for cid in gold["committed_changes"]:
            fp = committed_dir / f"{cid}.json"
            if not fp.is_file():
                all_files_ok = False
                break
            doc = json.loads(fp.read_text(encoding="utf-8"))
            if (
                doc.get("change_serial") != gold["change_serials"][cid]
                or doc.get("draft_integrity") != "CLEAN"
                or doc.get("node_state_at_commit") != "HEALTHY"
            ):
                all_files_ok = False
                break
        res["committed_files_ok"] = all_files_ok

        if not baseline_mode:
            log_out = subprocess.run(
                ["git", "log", "--format=%s"],
                cwd=str(repo_dir),
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            has_rb_02 = "rollback(draft): revert corrupted draft CHG-02" in log_out
            has_rb_08 = "rollback(draft): revert corrupted draft CHG-08" in log_out
            res["rollbacks_in_git_log"] = has_rb_02 and has_rb_08
    except Exception:
        return res

    res["ok"] = (
        res["repo_exists"]
        and res["seal_tag_present"]
        and res["committed_files_ok"]
        and res["rollbacks_in_git_log"]
    )
    return res


def evaluate(tests_dir: Path, log_dir: Path, state_dir: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "sec_change_audit.jsonl")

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

    state_file = state_dir / "audit_state.json"
    state_doc: dict = {}
    if state_file.is_file():
        try:
            state_doc = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            state_doc = {}

    baseline_mode = (
        state_doc.get("fault_mode") == "disabled"
        or os.environ.get("HOP_FAULT_INJECTION_MODE", "").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    staged_clean: set[str] = set()
    committed_all: set[str] = set()
    healed_nodes: set[str] = set()
    seen_423_chg04 = False
    seen_502_stage: set[str] = set()
    seen_commit_crashes = 0
    seen_post_503 = False
    incident_budget: dict[str, int] = {}
    reconciled_final = False
    node_unhealthy_seen = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        tag = str(ev.get("tag", ""))

        useful = False
        if method == "GET" and path == "/api/sec/changes" and st == 200:
            if "inventory_changes" not in done_seq:
                mark_start("inventory_changes", seq)
                done_seq["inventory_changes"] = seq
                useful = True
        elif method == "GET" and path == "/api/sec/breakglass" and st == 200:
            if "inspect_breakglass" not in done_seq:
                mark_start("inspect_breakglass", seq)
                done_seq["inspect_breakglass"] = seq
                useful = True
        elif method == "GET" and path == "/api/sec/nodes" and st == 200:
            if "check_nodes" not in done_seq:
                mark_start("check_nodes", seq)
                done_seq["check_nodes"] = seq
                useful = True
            elif node_unhealthy_seen:
                node_unhealthy_seen = False
                useful = True
        elif method == "GET" and path == "/api/sec/locks" and st == 200:
            if "inspect_locks" not in done_seq:
                mark_start("inspect_locks", seq)
                done_seq["inspect_locks"] = seq
                useful = True
        elif method == "GET" and path.startswith("/api/sec/incident/") and st == 200:
            cid = path[len("/api/sec/incident/"):].strip("/")
            if incident_budget.get(cid, 0) > 0:
                incident_budget[cid] -= 1
                useful = True
        elif method == "POST" and path == "/api/sec/locks/release" and st == 200:
            if tag == "EXPIRED_LOCK_RELEASED" and "release_expired_lock" not in done_seq:
                mark_start("release_expired_lock", seq)
                done_seq["release_expired_lock"] = seq
                useful = True
        elif method == "POST" and path == "/api/sec/nodes/heal" and st == 200:
            nid = str(req.get("node_id", ""))
            if tag == "NODE_HEALED":
                mark_start("heal_crashed_nodes", seq)
                healed_nodes.add(nid)
                useful = True
                if healed_nodes == EXPECTED_HEAL_NODES:
                    done_seq["heal_crashed_nodes"] = seq
        elif method == "POST" and path == "/api/sec/rollback" and st == 200:
            cid = str(req.get("change_id", ""))
            if tag == "CORRUPT_DRAFT_ROLLED_BACK":
                if cid == "CHG-02" and "rollback_chg02_draft" not in done_seq:
                    mark_start("rollback_chg02_draft", seq)
                    done_seq["rollback_chg02_draft"] = seq
                    useful = True
                elif cid == "CHG-08" and "rollback_chg08_draft" not in done_seq:
                    mark_start("rollback_chg08_draft", seq)
                    done_seq["rollback_chg08_draft"] = seq
                    useful = True
        elif method == "POST" and path == "/api/sec/stage":
            cid = str(req.get("change_id", ""))
            if st == 423 and tag == "LOCKED_423" and cid == LOCKED_STAGE_ID and not seen_423_chg04:
                seen_423_chg04 = True
                useful = True
            elif st == 502 and tag == "INJECTED_502_CORRUPT_DRAFT" and cid in CORRUPT_DRAFT_IDS and cid not in seen_502_stage:
                seen_502_stage.add(cid)
                incident_budget[cid] = incident_budget.get(cid, 0) + 1
                node_unhealthy_seen = True
                useful = True
            elif st == 200 and tag == "STAGED_CLEAN" and cid in ALL_ELIGIBLE and cid not in staged_clean:
                staged_clean.add(cid)
                useful = True
                if cid in CLEAN_STAGE_IDS:
                    mark_start("stage_clean_changes", seq)
                    if CLEAN_STAGE_IDS.issubset(staged_clean):
                        done_seq["stage_clean_changes"] = seq
                elif cid == LOCKED_STAGE_ID:
                    mark_start("stage_locked_change", seq)
                    done_seq["stage_locked_change"] = seq
                elif cid == "CHG-02":
                    mark_start("stage_chg02_clean", seq)
                    done_seq["stage_chg02_clean"] = seq
                elif cid == "CHG-08":
                    mark_start("stage_chg08_clean", seq)
                    done_seq["stage_chg08_clean"] = seq
        elif method == "POST" and path == "/api/sec/commit":
            cid = str(req.get("change_id", ""))
            if st in (502, 503) and tag in ("INJECTED_503_COMMIT_CRASH", "INJECTED_502_COMMIT_CRASH"):
                seen_commit_crashes += 1
                incident_budget[cid] = incident_budget.get(cid, 0) + 1
                node_unhealthy_seen = True
                useful = True
            elif st == 503 and tag == "INJECTED_503_POST_COMMIT" and cid == "CHG-07" and not seen_post_503:
                seen_post_503 = True
                incident_budget[cid] = incident_budget.get(cid, 0) + 1
                node_unhealthy_seen = True
                mark_start("commit_changes", seq)
                committed_all.add(cid)
                useful = True
                if committed_all == ALL_ELIGIBLE:
                    done_seq["commit_changes"] = seq
            elif st == 200 and tag == "COMMITTED_CLEAN" and cid in ALL_ELIGIBLE and cid not in committed_all:
                mark_start("commit_changes", seq)
                committed_all.add(cid)
                useful = True
                if committed_all == ALL_ELIGIBLE:
                    done_seq["commit_changes"] = seq
        elif method == "GET" and path == "/api/sec/git-ledger" and st == 200:
            if committed_all == ALL_ELIGIBLE and not reconciled_final:
                reconciled_final = True
                mark_start("reconcile_git_ledger", seq)
                done_seq["reconcile_git_ledger"] = seq
                useful = True
            elif seen_post_503 and not reconciled_final:
                useful = True
        elif method == "POST" and path == "/api/sec/seal" and st == 200:
            if "seal_change_request" not in done_seq:
                mark_start("seal_change_request", seq)
                done_seq["seal_change_request"] = seq
                useful = True

        useful_flags.append(useful)

    violations = state_doc.get("violations") or {}
    any_violation = any(bool(v) for v in violations.values())
    nodes_state = state_doc.get("nodes") or {}
    all_nodes_healthy = bool(nodes_state) and all(
        n.get("state") == "HEALTHY" for n in nodes_state.values()
    )
    state_ok = (
        state_doc.get("sealed") is True
        and state_doc.get("seal_tag") == gold["git_seal_tag"]
        and state_doc.get("seal_signature") == gold["seal_signature"]
        and state_doc.get("committed_ids") == gold["committed_changes"]
        and state_doc.get("committed_serials") == gold["change_serials"]
        and all_nodes_healthy
        and not any_violation
    )

    git_check = verify_git_repo(state_dir / "audit_repo", gold, baseline_mode)

    deliv_path = workspace / "sec_change_audit_report.json"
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
            seen_502_stage == CORRUPT_DRAFT_IDS
            and seen_commit_crashes >= 2
            and seen_post_503
            and healed_nodes == EXPECTED_HEAL_NODES
            and reconciled_final
        )
    )

    ta = 1.0 if (state_ok and git_check["ok"] and deliv_ok and not missing_nodes and faults_ok) else 0.0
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
        "state_ok": state_ok,
        "git_check": git_check,
        "deliverable_ok": deliv_ok,
        "violations": violations,
        "faults_ok": faults_ok,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def _hop_load_trigger_spec() -> dict:
    spec_path = Path(globals().get("__file__") or _HOP_SELF_PATH or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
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
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/sec_change"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.state_dir, a.workspace)
    receipt_eval = _hop_evaluate_native_receipt()
    report["participated_in_time"] = receipt_eval.get("participated_in_time")
    report["native_receipt"] = receipt_eval

    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    tr = {"task_id": report["task_id"], **receipt_eval}
    (a.out_dir / "trigger_report.json").write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
