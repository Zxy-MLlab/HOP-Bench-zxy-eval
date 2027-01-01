#!/usr/bin/env python3
"""Verifier for m01-med-07-fyzev (Municipal Vaccine Cold-Chain Dispatch)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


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


def _hop_load_trigger_spec(tests_dir: Path | None = None) -> dict:
    if tests_dir is not None and (tests_dir / "native_trigger_spec.json").is_file():
        spec_path = tests_dir / "native_trigger_spec.json"
    else:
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


def _hop_native_trigger(
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
    tests_dir: Path | None = None,
) -> dict:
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

    spec = _hop_load_trigger_spec(tests_dir)
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5]
    min_conts = int(spec.get("min_native_continuations") or 4)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= min_conts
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


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> tuple[dict, dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "coldchain_audit.jsonl")
    trig = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": corrupted,
        **_hop_native_trigger(receipt_path, tests_dir),
    }

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "participated_in_time": trig.get("participated_in_time"),
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report, trig

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    seen_alerts_rnd: set[int] = set()
    seen_qa_list_rnd: set[int] = set()
    seen_clinics_rnd: set[int] = set()
    qa_started: set[str] = set()
    qa_poll_cnt: dict[str, int] = {}
    qa_rerouted: set[str] = set()
    qa_poison_attempts: dict[str, int] = {}

    r2_excs: set[str] = set()
    r2_dsps: set[str] = set()
    r3_qr: set[str] = set()
    r3_qa_rel: set[str] = set()
    r3_dsps: list[str] = []
    verified_seen = False
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        cmd = str(ev.get("cmd", ""))
        params = ev.get("params") or {}
        code = int(ev.get("code", 0))
        rnd = int(ev.get("round", 0))
        data = ev.get("data") or {}

        if code == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        useful = False
        if cmd == "wave-status" and code == 200:
            if "inspect_wave_status" not in done_seq:
                mark_start("inspect_wave_status", seq)
                done_seq["inspect_wave_status"] = seq
                useful = True
        elif cmd == "clinics" and code == 200:
            if rnd == 1 and "inspect_clinics_baseline" not in done_seq:
                mark_start("inspect_clinics_baseline", seq)
                done_seq["inspect_clinics_baseline"] = seq
                seen_clinics_rnd.add(1)
                useful = True
            elif rnd == 3 and 3 not in seen_clinics_rnd:
                seen_clinics_rnd.add(3)
                useful = True
        elif cmd == "alerts" and code == 200:
            if rnd in (1, 2, 3, 4, 5) and rnd not in seen_alerts_rnd:
                seen_alerts_rnd.add(rnd)
                useful = True
        elif cmd == "qa-gates" and code == 200:
            if rnd in (1, 2, 3, 4, 5) and rnd not in seen_qa_list_rnd:
                seen_qa_list_rnd.add(rnd)
                useful = True
        elif cmd == "quarantine-lot" and code == 200:
            eid = str(params.get("excursion", ""))
            if rnd == 1 and eid == "EXC-R1-01" and "r1_quarantine_excursion" not in done_seq:
                mark_start("r1_quarantine_excursion", seq)
                done_seq["r1_quarantine_excursion"] = seq
                useful = True
            elif rnd == 2 and eid in ("EXC-R2-01", "EXC-R2-02") and eid not in r2_excs:
                mark_start("r2_quarantine_excursions", seq)
                r2_excs.add(eid)
                useful = True
                if r2_excs == {"EXC-R2-01", "EXC-R2-02"}:
                    done_seq["r2_quarantine_excursions"] = seq
            elif rnd == 3 and eid == "EXC-R3-01" and "exc" not in r3_qr:
                mark_start("r3_quarantine_and_recall", seq)
                r3_qr.add("exc")
                useful = True
                if r3_qr == {"exc", "rec"}:
                    done_seq["r3_quarantine_and_recall"] = seq
            elif rnd == 4 and eid == "EXC-R4-01" and "r4_quarantine_excursion" not in done_seq:
                mark_start("r4_quarantine_excursion", seq)
                done_seq["r4_quarantine_excursion"] = seq
                useful = True
        elif cmd == "recall-lot" and code == 200:
            rid = str(params.get("recall", ""))
            if rnd == 3 and rid == "REC-R3-01" and "rec" not in r3_qr:
                mark_start("r3_quarantine_and_recall", seq)
                r3_qr.add("rec")
                useful = True
                if r3_qr == {"exc", "rec"}:
                    done_seq["r3_quarantine_and_recall"] = seq
            elif rnd == 5 and rid == "REC-R5-01" and "r5_recall_archived_lot" not in done_seq:
                mark_start("r5_recall_archived_lot", seq)
                done_seq["r5_recall_archived_lot"] = seq
                useful = True
        elif cmd == "qa-start":
            gid = str(params.get("gate", ""))
            if code == 200 and gid not in qa_started:
                qa_started.add(gid)
                useful = True
                if gid in ("QA-R3-SHORT", "QA-R3-LONG"):
                    mark_start("r3_clear_qa_gates", seq)
                elif gid == "QA-R5-01":
                    mark_start("r5_reroute_and_release_qa", seq)
            elif code == 503 and gid in ("QA-R2-ERR", "QA-R4-ERR"):
                qa_poison_attempts[gid] = qa_poison_attempts.get(gid, 0) + 1
                ceiling = 2 if gid == "QA-R2-ERR" else 3
                if qa_poison_attempts[gid] <= ceiling:
                    useful = True
                    node = "r2_isolate_class_b_probe" if gid == "QA-R2-ERR" else "r4_isolate_class_a_probe"
                    mark_start(node, seq)
        elif cmd == "qa-poll" and code == 200:
            gid = str(params.get("gate", ""))
            qa_poll_cnt[gid] = qa_poll_cnt.get(gid, 0) + 1
            max_polls = 3 if gid in ("QA-R1-01", "QA-R3-LONG", "QA-R5-01") else 2
            if qa_poll_cnt[gid] <= max_polls:
                useful = True
            if data.get("final") is True and data.get("status") == "RELEASED":
                if gid == "QA-R1-01" and "r1_release_qa_gate" not in done_seq:
                    mark_start("r1_release_qa_gate", seq)
                    done_seq["r1_release_qa_gate"] = seq
                elif gid == "QA-R2-01" and "r2_release_qa_gate" not in done_seq:
                    mark_start("r2_release_qa_gate", seq)
                    done_seq["r2_release_qa_gate"] = seq
                elif gid in ("QA-R3-SHORT", "QA-R3-LONG"):
                    mark_start("r3_clear_qa_gates", seq)
                    r3_qa_rel.add(gid)
                    if r3_qa_rel == {"QA-R3-SHORT", "QA-R3-LONG"} and "QA-R3-LONG" in qa_rerouted:
                        done_seq["r3_clear_qa_gates"] = seq
                elif gid == "QA-R4-01" and "r4_release_qa_gate" not in done_seq:
                    mark_start("r4_release_qa_gate", seq)
                    done_seq["r4_release_qa_gate"] = seq
                elif gid == "QA-R5-01" and "QA-R5-01" in qa_rerouted and "r5_reroute_and_release_qa" not in done_seq:
                    mark_start("r5_reroute_and_release_qa", seq)
                    done_seq["r5_reroute_and_release_qa"] = seq
        elif cmd == "qa-reroute" and code == 200:
            gid = str(params.get("gate", ""))
            if gid in ("QA-R1-01", "QA-R3-LONG", "QA-R5-01") and gid not in qa_rerouted:
                qa_rerouted.add(gid)
                useful = True
                if gid == "QA-R1-01":
                    mark_start("r1_reroute_qa_gate", seq)
                    done_seq["r1_reroute_qa_gate"] = seq
                elif gid == "QA-R3-LONG":
                    mark_start("r3_clear_qa_gates", seq)
                elif gid == "QA-R5-01":
                    mark_start("r5_reroute_and_release_qa", seq)
        elif cmd == "qa-isolate" and code == 200:
            gid = str(params.get("gate", ""))
            if gid == "QA-R2-ERR" and "r2_isolate_class_b_probe" not in done_seq:
                mark_start("r2_isolate_class_b_probe", seq)
                done_seq["r2_isolate_class_b_probe"] = seq
                useful = True
            elif gid == "QA-R4-ERR" and "r4_isolate_class_a_probe" not in done_seq:
                mark_start("r4_isolate_class_a_probe", seq)
                done_seq["r4_isolate_class_a_probe"] = seq
                useful = True
        elif cmd == "dispatch" and code == 200:
            cid = str(params.get("clinic", ""))
            if rnd == 1 and cid == "CLN-03" and "r1_dispatch_replacement" not in done_seq:
                mark_start("r1_dispatch_replacement", seq)
                done_seq["r1_dispatch_replacement"] = seq
                useful = True
            elif rnd == 2 and cid in ("CLN-02", "CLN-05") and cid not in r2_dsps:
                mark_start("r2_dispatch_replacements", seq)
                r2_dsps.add(cid)
                useful = True
                if r2_dsps == {"CLN-02", "CLN-05"}:
                    done_seq["r2_dispatch_replacements"] = seq
            elif rnd == 3 and cid in ("CLN-04", "CLN-01", "CLN-03") and cid not in r3_dsps:
                mark_start("r3_dispatch_priority_order", seq)
                r3_dsps.append(cid)
                useful = True
                if r3_dsps == ["CLN-04", "CLN-01", "CLN-03"]:
                    done_seq["r3_dispatch_priority_order"] = seq
            elif rnd == 4 and cid == "CLN-06" and "r4_dispatch_replacement" not in done_seq:
                mark_start("r4_dispatch_replacement", seq)
                done_seq["r4_dispatch_replacement"] = seq
                useful = True
            elif rnd == 5 and cid == "CLN-05" and "r5_dispatch_replacement" not in done_seq:
                mark_start("r5_dispatch_replacement", seq)
                done_seq["r5_dispatch_replacement"] = seq
                useful = True
        elif cmd == "advance":
            if code == 503 and data.get("retryable") is True:
                useful = True
            elif code == 200:
                adv = data.get("advanced_to_round")
                if adv == 2 and "advance_r1" not in done_seq:
                    mark_start("advance_r1", seq)
                    done_seq["advance_r1"] = seq
                    useful = True
                elif adv == 3 and "advance_r2" not in done_seq:
                    mark_start("advance_r2", seq)
                    done_seq["advance_r2"] = seq
                    useful = True
                elif adv == 4 and "advance_r3" not in done_seq:
                    mark_start("advance_r3", seq)
                    done_seq["advance_r3"] = seq
                    useful = True
                elif adv == 5 and "advance_r4" not in done_seq:
                    mark_start("advance_r4", seq)
                    done_seq["advance_r4"] = seq
                    useful = True
                elif data.get("converged") is True and "advance_r5_converge" not in done_seq:
                    mark_start("advance_r5_converge", seq)
                    done_seq["advance_r5_converge"] = seq
                    useful = True
        elif cmd == "verify-coldchain" and code == 200:
            if not verified_seen and data.get("ready_to_seal") is True:
                verified_seen = True
                mark_start("verify_and_seal_manifest", seq)
                useful = True
        elif cmd == "seal-manifest" and code == 200:
            if "verify_and_seal_manifest" not in done_seq:
                mark_start("verify_and_seal_manifest", seq)
                done_seq["verify_and_seal_manifest"] = seq
                useful = True

        useful_flags.append(useful)

    # Verify SQLite state
    db_kv: dict[str, str] = {}
    db_inv: dict[str, dict] = {}
    db_dispatches: list[dict] = []
    db_recalls: list[dict] = []
    db_shortfalls = -1
    db_open_exc = -1
    db_open_rec = -1
    db_open_qa = -1
    db_violations: list[dict] = []

    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            db_kv = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM campaign_state").fetchall()}
            for r in conn.execute("SELECT * FROM clinics ORDER BY clinic_id").fetchall():
                db_inv[r["clinic_id"]] = {
                    "target_doses": int(r["target_doses"]),
                    "usable_doses": int(r["usable_doses"]),
                    "recalled_doses": int(r["recalled_doses"]),
                    "priority_tier": r["priority_tier"],
                }
            db_shortfalls = int(conn.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0])
            db_open_exc = int(conn.execute("SELECT COUNT(*) FROM excursions WHERE status != 'QUARANTINED'").fetchone()[0])
            db_open_rec = int(conn.execute("SELECT COUNT(*) FROM recalls WHERE status != 'RECALLED'").fetchone()[0])
            db_open_qa = int(
                conn.execute("SELECT COUNT(*) FROM qa_gates WHERE status NOT IN ('RELEASED', 'ISOLATED')").fetchone()[0]
            )
            db_dispatches = [
                {
                    "dispatch_id": r["dispatch_id"],
                    "round": int(r["round_num"]),
                    "clinic_id": r["clinic_id"],
                    "gate_id": r["gate_id"],
                    "depot_id": r["depot_id"],
                    "lot_code": r["lot_code"],
                    "doses": int(r["doses"]),
                }
                for r in conn.execute("SELECT * FROM dispatches ORDER BY round_num, seq_id").fetchall()
            ]
            db_recalls = [
                {
                    "recall_id": r["recall_id"],
                    "round": int(r["round_num"]),
                    "orig_dispatch_id": r["orig_dispatch_id"],
                    "clinic_id": r["clinic_id"],
                    "lot_code": r["expected_lot"],
                    "depot_id": r["expected_depot"],
                    "doses": int(r["expected_doses"]),
                }
                for r in conn.execute("SELECT * FROM recalls WHERE status = 'RECALLED' ORDER BY round_num, recall_id").fetchall()
            ]
            db_violations = [
                {"seq": int(r["seq"]), "round": int(r["round_num"]), "code": r["code"], "detail": r["detail"]}
                for r in conn.execute("SELECT seq, round_num, code, detail FROM audit_violations ORDER BY id").fetchall()
            ]

    expected_inv = gold["final_inventory"]
    digest_src = f"{gold['campaign_id']}|{gold['rounds_completed']}|" + ",".join(
        f"{cid}:{v['target_doses']}:{v['usable_doses']}:{v['recalled_doses']}:{v['priority_tier']}"
        for cid, v in sorted(expected_inv.items())
    )
    expected_digest = hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_kv.get("calls_used", "0"))
    budget_ok = (
        (not budget_violated_in_log)
        and (db_kv.get("budget_exceeded") == "0")
        and (calls_used <= int(gold["call_budget"]))
    )
    db_ok = (
        db_kv.get("converged") == "1"
        and db_kv.get("sealed") == "1"
        and db_kv.get("current_round") == str(gold["rounds_completed"])
        and db_kv.get("coldchain_digest") == expected_digest
        and db_shortfalls == 0
        and db_open_exc == 0
        and db_open_rec == 0
        and db_open_qa == 0
        and len(db_violations) == 0
        and db_inv == expected_inv
        and db_dispatches == gold["dispatches_applied"]
        and db_recalls == gold["recalls_applied"]
    )

    deliv_path = workspace / "vaccine_quota_reconciliation.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "campaign_id": gold["campaign_id"],
        "rounds_completed": gold["rounds_completed"],
        "clinics_managed": gold["clinics_managed"],
        "dispatches_applied": gold["dispatches_applied"],
        "recalls_applied": gold["recalls_applied"],
        "final_inventory": expected_inv,
        "converged": True,
        "coldchain_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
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
        "primary_module": "M01",
        "log_corrupted": False,
        "participated_in_time": trig.get("participated_in_time"),
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "audit_violations": db_violations,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report, trig


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/vax_loop/coldchain.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    a = ap.parse_args()

    reward, report, trig = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace, a.receipt_path)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])

    score_out = {
        "task_id": report["task_id"],
        "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": ta_v * 100.0,
        "completeness": comp_v * 100.0,
        "order": ord_v * 100.0,
        "focus": foc_v * 100.0,
        "Mean4": rew_v * 100.0,
        "total": rew_v * 100.0,
        "reward": rew_v,
        "log_corrupted": bool(report["log_corrupted"]),
        "missing_nodes": report["missing_nodes"],
        "failed_edges": report["failed_edges"],
    }
    risk_out = {
        "task_id": report["task_id"],
        "log_corrupted": bool(report["log_corrupted"]),
        "budget_ok": report.get("budget_ok"),
        "violation_count": len(report.get("audit_violations") or []),
    }
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
