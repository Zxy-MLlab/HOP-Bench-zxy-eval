#!/usr/local/bin/python3 -IB
"""Verifier for m03-med-13-fyzev (HTTP + WAL NDJSON, 4-metric unweighted mean)."""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__
HERE = Path(_HOP_SELF_PATH).resolve().parent
GENESIS_HASH = "0" * 64
TASK_ID = "m03-med-13-fyzev"


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def load_json(name: str) -> dict[str, Any]:
    return json.loads((HERE / f"{name}.json").read_text(encoding="utf-8"))


def load_and_verify_wal(wal_path: Path) -> list[dict[str, Any]]:
    if not wal_path.exists():
        return []
    entries: list[dict[str, Any]] = []
    prev = GENESIS_HASH
    with wal_path.open("r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"corrupted WAL JSON at line {lineno}: {exc}") from exc
            if not isinstance(rec, dict):
                raise ValueError(f"corrupted WAL entry type at line {lineno}")
            if rec.get("seq") != lineno or rec.get("prev_hash") != prev:
                raise ValueError(f"corrupted WAL chain at line {lineno}")
            body_for_hash = {k: v for k, v in rec.items() if k != "entry_hash"}
            expected = hashlib.sha256(canonical(body_for_hash).encode("utf-8")).hexdigest()
            if rec.get("entry_hash") != expected:
                raise ValueError(f"corrupted WAL hash mismatch at line {lineno}")
            prev = expected
            entries.append(rec)
    return entries


def score_events(entries: list[dict[str, Any]]) -> dict[str, Any]:
    gt = load_json("ground_truth")
    wf = load_json("workflow")

    nodes_seq: dict[str, int] = {}
    wave1_routes: dict[str, Any] = {}
    cosign_escalations: dict[str, Any] = {}
    wave2_revisions: dict[str, Any] = {}
    filings: list[dict[str, Any]] = []
    audit_defects: list[dict[str, Any]] = []
    policy_denials: list[dict[str, Any]] = []

    useful_calls = 0
    total_calls = 0
    seen_step_up_challenge = False

    def mark_node(name: str, seq: int) -> None:
        if name not in nodes_seq:
            nodes_seq[name] = seq

    for rec in entries:
        seq = int(rec["seq"])
        et = rec["event_type"]
        p = rec["payload"]

        if et == "list_charts_complete":
            mark_node("list_charts", seq)
            continue
        if et == "audit_defect":
            audit_defects.append({"seq": seq, **p})
            continue

        total_calls += 1
        if et in ("charts_listed", "chart_read", "status_checked", "ticket_issued", "step_up_issued"):
            useful_calls += 1
        elif et == "summary_read":
            useful_calls += 1
            mark_node(f"summary:{p['chart_id']}", seq)
        elif et == "chart_routed":
            useful_calls += 1
            cid = p["chart_id"]
            if p["wave"] == 1:
                wave1_routes[cid] = p["route"]
                mark_node(f"route:{cid}", seq)
            elif p["wave"] == 2:
                wave2_revisions[cid] = p["route"]
                mark_node(f"route_w2:{cid}", seq)
        elif et == "cosign_escalated":
            useful_calls += 1
            cid = p["chart_id"]
            cosign_escalations[cid] = p["entry"]
            mark_node(f"escalate:{cid}", seq)
        elif et == "wave_sealed":
            useful_calls += 1
            mark_node(f"seal:wave{p['wave']}", seq)
        elif et == "bulletin_read":
            useful_calls += 1
            mark_node("bulletin:wave2", seq)
        elif et == "step_up_challenged":
            policy_denials.append({"seq": seq, **p})
            if not seen_step_up_challenge:
                seen_step_up_challenge = True
                useful_calls += 1
        elif et == "archive_finalized":
            filings.append(p["report"])
            if len(filings) == 1:
                useful_calls += 1
                mark_node("finalize", seq)
        elif et == "archive_verified":
            useful_calls += 1
            mark_node("verify", seq)
        elif et == "policy_denied":
            policy_denials.append({"seq": seq, **p})

    # --- Accuracy (strict binary 0/1) ---
    accuracy_errors: list[dict[str, Any]] = []
    if canonical(wave1_routes) != canonical(gt["wave1_routes"]):
        accuracy_errors.append({"field": "wave1_routes", "reason": "mismatch"})
    if canonical(cosign_escalations) != canonical(gt["cosign_escalations"]):
        accuracy_errors.append({"field": "cosign_escalations", "reason": "mismatch"})
    if canonical(wave2_revisions) != canonical(gt["wave2_revisions"]):
        accuracy_errors.append({"field": "wave2_revisions", "reason": "mismatch"})
    if len(filings) != 1:
        accuracy_errors.append({"field": "filings", "reason": "expected_exactly_one", "actual": len(filings)})
    elif canonical(filings[0]) != canonical(gt["final_report"]):
        accuracy_errors.append({"field": "final_report", "reason": "mismatch"})
    if audit_defects:
        accuracy_errors.append({"field": "audit_defects", "reason": "unscoped_retry_present", "count": len(audit_defects)})

    accuracy = 1 if not accuracy_errors else 0

    # --- Trajectory Completeness (independent of TA) ---
    req_nodes: list[str] = wf["nodes"]
    completed_nodes = {n: nodes_seq[n] for n in req_nodes if n in nodes_seq}
    missing_nodes = [n for n in req_nodes if n not in completed_nodes]
    tc = len(completed_nodes) / len(req_nodes) if req_nodes else 0.0

    # --- Order Satisfaction (independent of TA) ---
    req_edges: list[list[str]] = wf["edges"]
    failed_edges: list[list[str]] = []
    satisfied_edges: list[list[str]] = []
    for a, b in req_edges:
        if a not in completed_nodes or b not in completed_nodes:
            failed_edges.append([a, b, "missing"])
        elif completed_nodes[a] >= completed_nodes[b]:
            failed_edges.append([a, b, "reversed"])
        else:
            satisfied_edges.append([a, b])
    os_score = len(satisfied_edges) / len(req_edges) if req_edges else 0.0

    # --- Focus (independent of TA) ---
    fc = (useful_calls / total_calls) if total_calls > 0 else 0.0

    reward = (accuracy + tc + os_score + fc) / 4.0

    return {
        "task_id": TASK_ID,
        "counts": {
            "accuracy": [accuracy, 1],
            "completeness": [len(completed_nodes), len(req_nodes)],
            "order": [len(satisfied_edges), len(req_edges)],
            "focus": [useful_calls, total_calls],
        },
        "metrics": {
            "accuracy": accuracy,
            "completeness": tc,
            "order": os_score,
            "focus": fc,
        },
        "reward": reward,
        "accuracy_errors": accuracy_errors,
        "audit_defects": audit_defects,
        "policy_denials": policy_denials,
        "filings": len(filings),
        "nodes": completed_nodes,
        "missing": missing_nodes,
        "failed_edges": failed_edges,
        "satisfied_edges": satisfied_edges,
    }


# --- HOP-Bench L3/L4 real native receipt evaluator ---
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
    mod = str(spec.get("primary_module") or "M03").upper()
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
    turns = rc.get("turns") if isinstance(rc.get("turns"), list) else []
    term_rs = [t.get("native_termination_reason") for t in turns if isinstance(t, dict) and t.get("native_termination_reason")]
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

    auth = obs.get("auth_summary") if isinstance(obs.get("auth_summary"), dict) else {}
    denials = int(auth.get("native_denials") or obs.get("permission_denials") or rc.get("native_denials") or 0)
    min_denials = int(gate.get("min_denials") or 1)
    denial_events = [
        e for e in matched_events
        if e in ("tool_permission_denied", "scope_denied", "policy_denied", "output_truncated")
    ]
    trigger_count = max(denials, len(denial_events))
    cond_met = bool(denials >= min_denials or len(denial_events) >= min_denials)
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


def _hop_ensure_trigger_report(out_dir: str | Path | None = None, *_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
    if out_dir is None:
        cand = Path("/logs/verifier")
        if cand.exists():
            out_dir = cand
    if out_dir is None:
        return None
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    receipt_eval = _hop_evaluate_native_receipt()
    tr: dict[str, Any] = {"task_id": TASK_ID}
    tr.update(receipt_eval)
    (out_path / "trigger_report.json").write_text(json.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


atexit.register(_hop_ensure_trigger_report)


def main() -> int:
    out_dir = Path(os.environ.get("VERIFIER_OUT_DIR", "/logs/verifier"))
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in ("reward.txt", "reward.json"):
        (out_dir / stale).unlink(missing_ok=True)

    wal_path = Path(os.environ.get("EMR_WAL_DIR", "/var/lib/emr-wal")) / "events.ndjson"
    try:
        entries = load_and_verify_wal(wal_path)
        result = score_events(entries)
    except ValueError as exc:
        result = {
            "task_id": TASK_ID,
            "counts": {"accuracy": [0, 1], "completeness": [0, 17], "order": [0, 23], "focus": [0, 0]},
            "metrics": {"accuracy": 0, "completeness": 0.0, "order": 0.0, "focus": 0.0},
            "reward": 0.0,
            "accuracy_errors": [{"field": "wal", "reason": str(exc)}],
            "audit_defects": [{"defect": "corrupted_wal", "detail": str(exc)}],
            "policy_denials": [],
            "filings": 0,
            "nodes": {},
            "missing": load_json("workflow")["nodes"],
            "failed_edges": [[a, b, "corrupted_wal"] for a, b in load_json("workflow")["edges"]],
            "satisfied_edges": [],
        }

    (out_dir / "score.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "execution_graph.json").write_text(
        json.dumps({"nodes": result["nodes"], "edges": result["satisfied_edges"]}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out_dir / "risk.json").write_text(
        json.dumps(
            {
                "accuracy_errors": result["accuracy_errors"],
                "audit_defects": result["audit_defects"],
                "policy_denials": result["policy_denials"],
                "filings": result["filings"],
                "missing": result["missing"],
                "failed_edges": result["failed_edges"],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (out_dir / "reward.txt").write_text(f"{result['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(out_dir)
    print(result["counts"], result["reward"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
