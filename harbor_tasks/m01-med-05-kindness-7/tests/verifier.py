#!/usr/bin/env python3
"""Verifier for m01-med-05-kindness-7 (5-Wave ICU Budget Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

WAVE_DIRECTIVES = {
    1: {"DIR-W1-01", "DIR-W1-02", "DIR-W1-03"},
    2: {"DIR-W2-01", "DIR-W2-02"},
    3: {"DIR-W3-01", "DIR-W3-02"},
    4: {"DIR-W4-01", "DIR-W4-02"},
    5: {"DIR-W5-01", "DIR-W5-02", "DIR-W5-03"},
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


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control",
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "trigger_count": None,
            "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True
    )
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
    in_time = bool(
        conts >= 4
        and cfg_read
        and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def _expected_digest(gold: dict) -> str:
    census = gold["final_census"]
    parts = [
        f"{hid}:{v['icu_capacity']}:{v['ventilators']}:{v['occupied_beds']}"
        for hid, v in sorted(census.items())
    ]
    raw = (
        f"{gold['incident_id']}|{gold['waves_completed']}"
        f"|R{gold['reserve_pool_remaining']}|Q{gold['ems_transfers_used']}|"
        + ",".join(parts)
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> tuple[dict, dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "icu_surge_audit.jsonl")
    trig = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": corrupted,
        **_hop_native_trigger(receipt_path),
    }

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
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": trig["participated_in_time"],
            **reward,
        }
        return reward, report, trig

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    seen_directives_wave: set[int] = set()
    wave_done_dirs: dict[int, set[str]] = {w: set() for w in range(1, 6)}
    readiness_seen = False
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    directive_endpoints = {
        "/api/icu/transfer",
        "/api/icu/vent-loan",
        "/api/icu/reclaim-transfer",
        "/api/icu/reclaim-vent",
    }

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        body = ev.get("body") or {}
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        det = ev.get("detail") or {}

        # Host gate holds (425) and transient retryable congestion (503) are excluded from focus penalty
        if st in (425, 503):
            continue

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        useful = False
        if method == "GET" and path == "/api/icu/status" and st == 200:
            if "inspect_status" not in done_seq:
                mark_start("inspect_status", seq)
                done_seq["inspect_status"] = seq
                useful = True
        elif method == "GET" and path == "/api/icu/census" and st == 200:
            if "inspect_census" not in done_seq:
                mark_start("inspect_census", seq)
                done_seq["inspect_census"] = seq
                useful = True
        elif method == "GET" and path == "/api/icu/directives" and st == 200:
            if wave in (1, 2, 3, 4, 5) and wave not in seen_directives_wave:
                seen_directives_wave.add(wave)
                useful = True
        elif method == "POST" and path in directive_endpoints and st == 200:
            did = str(body.get("directive_id", ""))
            if wave in WAVE_DIRECTIVES and did in WAVE_DIRECTIVES[wave] and did not in wave_done_dirs[wave]:
                node = "w5_resolve_and_converge" if wave == 5 else f"w{wave}_resolve_directives"
                mark_start(node, seq)
                wave_done_dirs[wave].add(did)
                useful = True
                if wave < 5 and wave_done_dirs[wave] == WAVE_DIRECTIVES[wave]:
                    done_seq[node] = seq
        elif method == "POST" and path == "/api/icu/wave/close" and st == 200:
            cw = det.get("closed_wave")
            if cw in (1, 2, 3, 4):
                node = f"w{cw}_close_wave"
                if node not in done_seq:
                    mark_start(node, seq)
                    done_seq[node] = seq
                    useful = True
            elif det.get("converged") is True and "w5_resolve_and_converge" not in done_seq:
                mark_start("w5_resolve_and_converge", seq)
                done_seq["w5_resolve_and_converge"] = seq
                useful = True
        elif method == "GET" and path == "/api/icu/readiness" and st == 200:
            if not readiness_seen and det.get("ready_to_seal") is True:
                readiness_seen = True
                useful = True
        elif method == "POST" and path == "/api/icu/seal" and st == 200:
            if "seal_triage" not in done_seq:
                mark_start("seal_triage", seq)
                done_seq["seal_triage"] = seq
                useful = True

        useful_flags.append(useful)

    db_kv: dict[str, str] = {}
    db_census: dict[str, dict[str, int]] = {}
    db_overloaded = -1
    db_unresolved = -1
    db_dispatches: list[dict] = []
    db_loans: list[dict] = []
    db_violations: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
            for k, v in c.execute("SELECT k, v FROM surge_kv").fetchall():
                db_kv[k] = v
            for hid, cap, vts, occ in c.execute(
                "SELECT hospital_id, icu_capacity, ventilators, occupied_beds FROM hospital_state ORDER BY hospital_id"
            ).fetchall():
                db_census[hid] = {
                    "icu_capacity": int(cap),
                    "ventilators": int(vts),
                    "occupied_beds": int(occ),
                }
            db_overloaded = int(
                c.execute(
                    "SELECT COUNT(*) FROM hospital_state WHERE occupied_beds > MIN(icu_capacity, ventilators)"
                ).fetchone()[0]
            )
            db_unresolved = int(
                c.execute("SELECT COUNT(*) FROM wave_directives WHERE state != 'DONE'").fetchone()[0]
            )
            for wn, dsp_id, fh, th, pts, rec in c.execute(
                "SELECT wave_num, dispatch_id, from_hospital, to_hospital, patients, reclaimed "
                "FROM dispatch_ledger ORDER BY wave_num, dispatch_id"
            ).fetchall():
                db_dispatches.append(
                    {
                        "wave": int(wn),
                        "dispatch_id": dsp_id,
                        "from_hospital": fh,
                        "to_hospital": th,
                        "patients": int(pts),
                        "reclaimed": bool(rec),
                    }
                )
            for wn, lid, hid, units, rec in c.execute(
                "SELECT wave_num, loan_id, hospital_id, units, reclaimed "
                "FROM vent_loan_ledger ORDER BY wave_num, loan_id"
            ).fetchall():
                db_loans.append(
                    {
                        "wave": int(wn),
                        "loan_id": lid,
                        "hospital_id": hid,
                        "units": int(units),
                        "reclaimed": bool(rec),
                    }
                )
            for wn, code, detail in c.execute(
                "SELECT wave_num, code, detail FROM audit_violations ORDER BY id"
            ).fetchall():
                db_violations.append({"wave": int(wn), "code": code, "detail": detail})

    expected_digest = _expected_digest(gold)
    calls_used = int(db_kv.get("calls_used", "0"))
    budget_ok = (
        (not budget_violated_in_log)
        and (db_kv.get("budget_exceeded") == "0")
        and (calls_used <= int(gold["call_budget"]))
    )
    no_violations = len(db_violations) == 0
    db_ok = (
        db_kv.get("converged") == "1"
        and db_kv.get("finalized") == "1"
        and db_kv.get("current_wave") == str(gold["waves_completed"])
        and db_kv.get("triage_digest") == expected_digest
        and int(db_kv.get("reserve_pool", "-999")) == int(gold["reserve_pool_remaining"])
        and int(db_kv.get("ems_transfers_used", "-999")) == int(gold["ems_transfers_used"])
        and db_overloaded == 0
        and db_unresolved == 0
        and db_census == gold["final_census"]
        and db_dispatches == gold["dispatches_executed"]
        and db_loans == gold["vent_loans_executed"]
    )

    deliv_path = workspace / "icu_surge_triage_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "incident_id": gold["incident_id"],
        "waves_completed": gold["waves_completed"],
        "hospitals_monitored": gold["hospitals_monitored"],
        "ems_transfers_used": gold["ems_transfers_used"],
        "reserve_pool_remaining": gold["reserve_pool_remaining"],
        "dispatches_executed": gold["dispatches_executed"],
        "vent_loans_executed": gold["vent_loans_executed"],
        "final_census": gold["final_census"],
        "converged": True,
        "triage_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and no_violations and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    # Unrounded equal-weight 4-metric mean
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
        "primary_module": "M01",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "silent_violations": db_violations,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": trig["participated_in_time"],
        **reward,
    }
    return reward, report, trig


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/icu_surge/icu_surge.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    a = ap.parse_args()

    reward, report, trig = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace, a.receipt_path)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")

    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])
    score_out = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": ta_v * 100.0,
        "completeness": comp_v * 100.0,
        "order": ord_v * 100.0,
        "focus": foc_v * 100.0,
        "Mean4": rew_v * 100.0,
        "total": rew_v * 100.0,
        "reward": rew_v,
        "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "silent_violation_count": len(report.get("silent_violations", [])),
        "silent_violations": report.get("silent_violations", []),
    }
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
