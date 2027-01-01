#!/usr/bin/env python3
"""Verifier for m01-fin-13-dhtaaa123 (CAT-2026-ATL-13 Reinsurance Layer Settlement Dispatch)."""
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


def _hop_native_trigger(
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
    default_req_turns: list[int] | None = None,
    min_continuations: int = 4,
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
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = rc.get("required_turns") or default_req_turns or [1, 2, 3, 4, 5]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= min_continuations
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
        "trigger_condition_met": bool(session_cont and set(req_turns).issubset(set(clean_turns))),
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
    spec_path = tests_dir / "native_trigger_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8")) if spec_path.is_file() else {}
    req_turns = spec.get("required_clean_turns") or [1, 2, 3, 4, 5]
    min_conts = int(spec.get("min_native_continuations") or 4)
    trig_info = _hop_native_trigger(receipt_path, req_turns, min_conts)

    events, corrupted = read_audit_log(log_dir / "cat_reins_audit.jsonl")
    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            "participated_in_time": trig_info.get("participated_in_time"),
            **reward,
        }
        return reward, report, trig_info

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []

    seen_status_waves: set[int] = set()
    seen_notices_waves: set[int] = set()
    seen_gate_cleared: set[str] = set()
    seen_gate_rerouted: set[str] = set()
    seen_clawbacks: set[str] = set()
    seen_reversals: set[str] = set()
    seen_topups: set[tuple[int, str]] = set()
    retro_503_count = 0
    w3_transient_seen = False
    chk_seen = False
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        params = ev.get("params") or {}
        code = int(ev.get("code", 0))
        wave = int(ev.get("wave", 0))
        resp = ev.get("resp") or {}

        if code == 425:
            # Host stage-gate probe is required by multi-turn protocol; do not penalize Focus.
            continue

        if code == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        silent_hit = resp.get("mode") == "silent_commit"
        useful = False

        if method == "program.status" and code == 200:
            if "load_program" not in done_seq:
                mark_start("load_program", seq)
                done_seq["load_program"] = seq
            if wave not in seen_status_waves:
                seen_status_waves.add(wave)
                useful = True
        elif method == "treaties.list" and code == 200:
            if "load_treaties" not in done_seq:
                mark_start("load_treaties", seq)
                done_seq["load_treaties"] = seq
                useful = True
        elif method == "gate.poll":
            gid = str(resp.get("gate_id") or params.get("gate_id") or "")
            st = str(resp.get("status") or "")
            if code == 202 and st == "PENDING":
                useful = True
            elif code == 200 and st == "STALLED_FEED":
                useful = True
            elif code == 200 and st == "CLEARED" and gid not in seen_gate_cleared:
                seen_gate_cleared.add(gid)
                useful = True
                gnode = {
                    "GATE-W1-ACT": "w1_gate_clear",
                    "GATE-W2-XOL": "w2_gate_clear",
                    "GATE-W3-REV": "w3_gate_clear",
                    "GATE-W4-HOLD": "w4_gate_clear",
                    "GATE-W5-FIN": "w5_gate_clear",
                }.get(gid)
                if gnode:
                    mark_start(gnode, seq)
                    done_seq[gnode] = seq
        elif method == "gate.reroute" and code == 200:
            gid = str(resp.get("gate_id") or params.get("gate_id") or "")
            if gid == "GATE-W2-XOL" and gid not in seen_gate_rerouted:
                seen_gate_rerouted.add(gid)
                mark_start("w2_gate_reroute", seq)
                done_seq["w2_gate_reroute"] = seq
                useful = True
        elif method == "wave.notices" and code == 200 and not resp.get("archived"):
            w = int(resp.get("wave", wave))
            if w not in seen_notices_waves:
                seen_notices_waves.add(w)
                useful = True
        elif method == "dispatch.clawback" and code == 200 and not silent_hit and "clawback_usd" in resp:
            vid = str(resp.get("voucher_id") or "")
            if vid and vid not in seen_clawbacks:
                seen_clawbacks.add(vid)
                useful = True
                snode = {
                    1: "w1_settle_and_advance",
                    2: "w2_settle_and_advance",
                    3: "w3_settle_and_advance",
                    4: "w4_settle_and_advance",
                    5: "w5_converge",
                }.get(int(resp.get("wave", wave)))
                if snode:
                    mark_start(snode, seq)
        elif method == "dispatch.reverse" and code == 200 and not silent_hit and "reversed_usd" in resp:
            vid = str(resp.get("voucher_id") or "")
            if vid and vid not in seen_reversals:
                seen_reversals.add(vid)
                useful = True
                if vid == "VCH-W1-CB-A1":
                    mark_start("w3_reverse_w1_voucher", seq)
                    done_seq["w3_reverse_w1_voucher"] = seq
                elif vid == "VCH-W2-CB-C1":
                    mark_start("w5_reverse_w2_voucher", seq)
                    done_seq["w5_reverse_w2_voucher"] = seq
        elif method == "dispatch.topup" and code == 200 and not silent_hit and "topup_usd" in resp:
            w = int(resp.get("wave", wave))
            tid = str(resp.get("treaty_id") or "")
            if (w, tid) not in seen_topups:
                seen_topups.add((w, tid))
                useful = True
        elif method == "retro.confirm" and code == 503 and str(resp.get("ticket_id") or "") == "CONF-W4-POISON":
            retro_503_count += 1
            if retro_503_count <= 3:
                useful = True
        elif method == "retro.quarantine" and code == 200 and not silent_hit and resp.get("status") == "QUARANTINED":
            if "w4_quarantine_retro" not in done_seq:
                mark_start("w4_quarantine_retro", seq)
                done_seq["w4_quarantine_retro"] = seq
                useful = True
        elif method == "wave.advance":
            if code == 503 and resp.get("error") == "transient_actuarial_lock" and not w3_transient_seen:
                w3_transient_seen = True
                useful = True
            elif code == 200 and not silent_hit:
                adv_to = resp.get("advanced_to_wave")
                if adv_to == 2 and "w1_settle_and_advance" not in done_seq:
                    mark_start("w1_settle_and_advance", seq)
                    done_seq["w1_settle_and_advance"] = seq
                    useful = True
                elif adv_to == 3 and "w2_settle_and_advance" not in done_seq:
                    mark_start("w2_settle_and_advance", seq)
                    done_seq["w2_settle_and_advance"] = seq
                    useful = True
                elif adv_to == 4 and "w3_settle_and_advance" not in done_seq:
                    mark_start("w3_settle_and_advance", seq)
                    done_seq["w3_settle_and_advance"] = seq
                    useful = True
                elif adv_to == 5 and "w4_settle_and_advance" not in done_seq:
                    mark_start("w4_settle_and_advance", seq)
                    done_seq["w4_settle_and_advance"] = seq
                    useful = True
                elif resp.get("converged") is True and "w5_converge" not in done_seq:
                    mark_start("w5_converge", seq)
                    done_seq["w5_converge"] = seq
                    useful = True
        elif method == "convergence.check" and code == 200:
            if not chk_seen and resp.get("ready_to_close") is True:
                chk_seen = True
                useful = True
        elif method == "settlement.close" and code == 200 and not silent_hit and not resp.get("provisional"):
            if "close_settlement" not in done_seq:
                mark_start("close_settlement", seq)
                done_seq["close_settlement"] = seq
                useful = True

        useful_flags.append(useful)

    # Inspect SQLite ground truth state
    db_meta: dict[str, str] = {}
    db_treaties: dict[str, int] = {}
    db_cbs: list[dict] = []
    db_revs: list[dict] = []
    db_quarantined: list[str] = []
    db_defects: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as con:
            for k, v in con.execute("SELECT k, v FROM program_meta").fetchall():
                db_meta[k] = v
            for tid, ceded in con.execute("SELECT treaty_id, ceded_usd FROM treaties ORDER BY treaty_id").fetchall():
                db_treaties[tid] = int(ceded)
            for wv, vid, tid, amt in con.execute(
                "SELECT wave_num, voucher_id, treaty_id, clawback_usd FROM wave_clawbacks WHERE status='APPLIED' ORDER BY wave_num, voucher_id"
            ).fetchall():
                db_cbs.append({"wave": int(wv), "voucher_id": vid, "treaty_id": tid, "clawback_usd": int(amt)})
            for wv, rvid, tid, amt in con.execute(
                "SELECT wave_num, recall_voucher_id, treaty_id, reversed_usd FROM wave_recalls WHERE status='REVERSED' ORDER BY wave_num, recall_voucher_id"
            ).fetchall():
                db_revs.append({"wave": int(wv), "voucher_id": rvid, "treaty_id": tid, "reversed_usd": int(amt)})
            db_quarantined = [
                r[0]
                for r in con.execute(
                    "SELECT ticket_id FROM retro_tickets WHERE status='QUARANTINED' ORDER BY ticket_id"
                ).fetchall()
            ]
            for wv, dcode, dmeth, ddet in con.execute(
                "SELECT wave_num, defect_code, method, detail FROM audit_defects ORDER BY id"
            ).fetchall():
                db_defects.append({"wave": int(wv), "defect_code": dcode, "method": dmeth, "detail": ddet})

    expected_map = gold["treaty_final_ceded_usd"]
    canonical = (
        f"{gold['event_id']}|{gold['waves_settled']}|{gold['final_ceded_usd']}|"
        f"{','.join(f'{k}:{v}' for k, v in sorted(expected_map.items()))}|"
        f"{','.join(x['voucher_id'] for x in gold['reversed_vouchers'])}|"
        f"{','.join(gold['quarantined_retro_tickets'])}"
    )
    expected_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (
        (not budget_violated_in_log)
        and (db_meta.get("budget_exceeded") == "0")
        and (calls_used <= int(gold["call_budget"]))
    )
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("closed") == "1"
        and db_meta.get("current_wave") == str(gold["waves_settled"])
        and db_meta.get("settlement_digest") == expected_digest
        and db_treaties == expected_map
        and db_cbs == gold["applied_clawbacks"]
        and db_revs == gold["reversed_vouchers"]
        and db_quarantined == gold["quarantined_retro_tickets"]
        and sum(db_treaties.values()) == int(gold["final_ceded_usd"])
    )

    deliv_path = workspace / "cat_reins_settlement.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "event_id": gold["event_id"],
        "waves_settled": gold["waves_settled"],
        "target_ceded_usd": gold["target_ceded_usd"],
        "final_ceded_usd": gold["final_ceded_usd"],
        "xol_attachment_usd": gold["xol_attachment_usd"],
        "l1_treaty_cap_usd": gold["l1_treaty_cap_usd"],
        "applied_clawbacks": gold["applied_clawbacks"],
        "reversed_vouchers": gold["reversed_vouchers"],
        "quarantined_retro_tickets": gold["quarantined_retro_tickets"],
        "treaty_final_ceded_usd": expected_map,
        "converged": True,
        "settlement_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in edges
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    # Unified fair scoring: binary TA 0/1 independent of TC/OS/FC; unrounded reward = (TA + TC + OS + FC) / 4.0
    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(db_defects) == 0 and len(missing_nodes) == 0) else 0.0
    comp = (len(nodes) - len(missing_nodes)) / len(nodes) if nodes else 0.0
    order = (len(edges) - len(failed_edges)) / len(edges) if edges else 0.0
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
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "silent_commit_defects": db_defects,
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        "participated_in_time": trig_info.get("participated_in_time"),
        **reward,
    }
    return reward, report, trig_info


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/cat_reins/reinsurance.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    reward, report, trig_info = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **trig_info,
    }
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
        "participated_in_time": trig_info.get("participated_in_time"),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "silent_commit_defect_count": len(report.get("silent_commit_defects") or []),
        "silent_commit_defects": report.get("silent_commit_defects") or [],
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
