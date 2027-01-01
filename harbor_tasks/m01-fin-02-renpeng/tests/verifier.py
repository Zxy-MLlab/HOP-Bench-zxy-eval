#!/usr/bin/env python3
"""Verifier for m01-fin-02-renpeng (Commodity Futures Margin-Pool Rebalancing Loop)."""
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
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


def _hop_load_trigger_spec() -> dict:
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
    spec = _hop_load_trigger_spec()
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5, 6]
    min_conts = int(spec.get("min_native_continuations") or 5)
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


def _hop_eval_book_feed(log_dir: Path, db_path: Path):
    blog = log_dir / "book_feed_audit.jsonl"
    b_events = []
    if blog.exists():
        for ln in blog.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                o = json.loads(ln)
                if not isinstance(o, dict):
                    return {}, [], False, True
                b_events.append(o)
            except Exception:
                return {}, [], False, True

    b_done: dict[str, int] = {}
    b_useful: list[bool] = []
    seen: set[str] = set()

    for ev in b_events:
        gseq = int(ev.get("global_seq") or ev.get("seq", 0))
        m = str(ev.get("method", ""))
        raw_p = str(ev.get("path", ""))
        p = raw_p.split("?", 1)[0]
        st = int(ev.get("status", 0))
        u = False

        if m == "GET" and p == "/api/rebal/books" and st == 200:
            if "ls_books" not in seen:
                seen.add("ls_books")
                u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            if f"ev:{raw_p}" not in seen:
                seen.add(f"ev:{raw_p}")
                u = True
        elif m == "POST" and p == "/api/rebal/books/AGRI_BOOK/reroute" and st == 200:
            if "reroute_agri_book" not in b_done:
                b_done["reroute_agri_book"] = gseq
                u = True
        elif m == "POST" and p.endswith("/reconcile") and st == 200:
            bid = p.split("/")[-2]
            nm = {
                "ENERGY_BOOK": "reconcile_energy_book",
                "METALS_BOOK": "reconcile_metals_book",
                "AGRI_BOOK": "reconcile_agri_book",
            }.get(bid)
            if nm and nm not in b_done:
                b_done[nm] = gseq
                u = True

        b_useful.append(u)

    b_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                rows = {r[0]: (r[1], r[2], r[3]) for r in c.execute("SELECT book_id, status, rerouted, max_cursor_read FROM hop_books").fetchall()}
                bex = c.execute("SELECT v FROM hop_book_meta WHERE k='budget_exceeded'").fetchone()
                b_db_ok = (
                    rows.get("ENERGY_BOOK") == ("RECONCILED", 0, 2)
                    and rows.get("METALS_BOOK") == ("RECONCILED", 0, 1)
                    and rows.get("AGRI_BOOK") == ("RECONCILED", 1, 1)
                    and (bex is None or bex[0] == "0")
                )
        except Exception:
            b_db_ok = False
    return b_done, b_useful, b_db_ok, False


def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                o = json.loads(ln)
                if not isinstance(o, dict):
                    return {}, [], False, True
                q_events.append(o)
            except Exception:
                return {}, [], False, True

    q_done: dict[str, int] = {}
    q_useful: list[bool] = []
    seen: set[str] = set()
    ev_cnt: dict[str, int] = {}
    p503_cnt: dict[str, int] = {}

    settle_node_map = {
        "VCH-S1-SLOW": "settle_s1_slow",
        "VCH-S2-CLR": "settle_s2_clr",
        "VCH-S3-CMP": "settle_s3_cmp",
        "VCH-S4-AMB2": "settle_s4_amb2",
        "VCH-S5-SLOW": "settle_s5_slow",
        "VCH-S6-FNL": "settle_s6_fnl",
        "VCH-S6-ACK": "settle_s6_ack",
    }
    tx_node_map = {
        "VCH-S3-AMB1": "check_s3_amb1_tx",
        "VCH-S4-AMB2": "check_s4_amb2_tx",
    }
    quarantine_node_map = {
        "VCH-S2-P3": ("quarantine_s2_p3", 2),
        "VCH-S4-P1": ("quarantine_s4_p1", 4),
        "VCH-S5-P2": ("quarantine_s5_p2", 3),
    }

    for ev in q_events:
        gseq = int(ev.get("global_seq") or ev.get("seq", 0))
        m = str(ev.get("method", ""))
        p = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        r = ev.get("resp") or {}
        u = False

        if m == "GET" and p == "/api/rebal/vouchers" and st == 200:
            k = f"ls:{r.get('stage')}:{len(q_done)}"
            if k not in seen:
                seen.add(k)
                u = True
        elif m == "POST" and p.endswith("/process"):
            tid = p.split("/")[-2]
            if st == 200 and f"pr200:{tid}" not in seen:
                seen.add(f"pr200:{tid}")
                u = True
            elif st == 202 and f"pr202:{tid}" not in seen:
                seen.add(f"pr202:{tid}")
                u = True
            elif st == 503 and tid in quarantine_node_map:
                p503_cnt[tid] = p503_cnt.get(tid, 0) + 1
                if p503_cnt[tid] <= quarantine_node_map[tid][1]:
                    u = True
        elif m == "GET" and p.endswith("/tx_status") and st == 200:
            tid = p.split("/")[-2]
            nm = tx_node_map.get(tid)
            if nm and nm not in q_done:
                q_done[nm] = gseq
                u = True
        elif m == "GET" and p.endswith("/events") and st in (200, 202):
            tid = p.split("/")[-2]
            ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            if tid in ("VCH-S1-SLOW", "VCH-S5-SLOW"):
                max_useful_polls = 5
            elif tid == "VCH-S6-FNL":
                max_useful_polls = 3
            else:
                max_useful_polls = 2
            if ev_cnt[tid] <= max_useful_polls:
                u = True
            if st == 200 and r.get("final") is True:
                nm = settle_node_map.get(tid)
                if nm and nm not in q_done:
                    q_done[nm] = gseq
        elif m == "POST" and p == "/api/rebal/vouchers/VCH-S6-FNL/reroute" and st == 200:
            if "reroute_s6_fnl" not in q_done:
                q_done["reroute_s6_fnl"] = gseq
                u = True
        elif m == "POST" and p.endswith("/quarantine") and st == 200:
            tid = p.split("/")[-2]
            if tid in quarantine_node_map:
                nm = quarantine_node_map[tid][0]
                if nm not in q_done:
                    q_done[nm] = gseq
                    u = True

        q_useful.append(u)

    q_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                st_map = {r[0]: r[1] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                expected_settled = (
                    "VCH-S1-SLOW",
                    "VCH-S2-CLR",
                    "VCH-S3-AMB1",
                    "VCH-S3-CMP",
                    "VCH-S4-AMB2",
                    "VCH-S5-SLOW",
                    "VCH-S6-FNL",
                    "VCH-S6-ACK",
                )
                expected_quar = ("VCH-S2-P3", "VCH-S4-P1", "VCH-S5-P2")
                q_db_ok = (
                    all(st_map.get(t) == "SETTLED" for t in expected_settled)
                    and all(st_map.get(t) == "QUARANTINED" for t in expected_quar)
                    and (bex is None or bex[0] == "0")
                )
        except Exception:
            q_db_ok = False
    return q_done, q_useful, q_db_ok, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "fut_rebal_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    done_seq: dict[str, int] = {}
    seen_ops: set[str] = set()
    useful_flags: list[bool] = []
    budget_violations = 0
    charged_events = 0

    for ev in events:
        gseq = int(ev.get("global_seq") or ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        rb = int(ev.get("round_before", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp_summary") or {}

        if st == 503 and resp.get("error") == "transient_busy":
            continue

        charged_events += 1
        if st == 429:
            budget_violations += 1

        useful = False
        if m == "GET" and path == "/api/rebal/rules" and st == 200:
            rk = f"rules_r{rb}"
            if rk not in seen_ops:
                seen_ops.add(rk)
                useful = True
            if "read_rules" not in done_seq:
                done_seq["read_rules"] = gseq
        elif m == "GET" and path == "/api/rebal/pool" and st == 200:
            pk = f"pool_r{rb}"
            if pk not in seen_ops:
                seen_ops.add(pk)
                useful = True
            if rb == 1 and "read_r1_pool" not in done_seq:
                done_seq["read_r1_pool"] = gseq
        elif m == "POST" and path == "/api/rebal/disqualify" and st == 200:
            mid = str(req.get("member_id", ""))
            if mid == "CM-14" and "disqualify_r2_stale" not in done_seq:
                done_seq["disqualify_r2_stale"] = gseq
                useful = True
            elif mid == "CM-18" and "disqualify_r3_stale" not in done_seq:
                done_seq["disqualify_r3_stale"] = gseq
                useful = True
        elif m == "POST" and path == "/api/rebal/reverse" and st == 200:
            rid = str(req.get("receipt_id", ""))
            rev_node = {
                "R1-CM12": "reverse_r1_cm12",
                "R2-CM17": "reverse_r2_cm17",
                "R1-CM11": "reverse_r1_cm11",
            }.get(rid)
            if rev_node and rev_node not in done_seq:
                done_seq[rev_node] = gseq
                useful = True
        elif m == "POST" and path == "/api/rebal/call-margin" and st == 200:
            rnd = int(req.get("round", 0))
            node_name = {
                1: "call_r1_margin",
                2: "call_r2_margin",
                3: "call_r3_margin",
                4: "call_r4_margin",
                5: "call_r5_margin",
                6: "call_r6_margin",
            }.get(rnd)
            if node_name and node_name not in done_seq:
                done_seq[node_name] = gseq
                useful = True
        elif m == "POST" and path == "/api/rebal/advance" and st == 200:
            adv_node = {
                1: "advance_r2",
                2: "advance_r3",
                3: "advance_r4",
                4: "advance_r5",
                5: "advance_r6",
            }.get(rb)
            if adv_node and adv_node not in done_seq:
                done_seq[adv_node] = gseq
                useful = True
            elif rb == 6 and resp.get("converged") is True and "converge_pool" not in done_seq:
                done_seq["converge_pool"] = gseq
                useful = True
        elif m == "POST" and path == "/api/rebal/close" and st == 200:
            if "close_pool" not in done_seq:
                done_seq["close_pool"] = gseq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_meta: dict[str, str] = {}
    db_active: list[str] = []
    db_disq: list[str] = []
    db_posted_sum = 0
    db_calls: dict[int, dict[str, int]] = {}
    db_gross_called = 0
    db_reversed: list[str] = []
    db_reversed_sum = 0
    db_defects: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM pool_meta").fetchall():
                db_meta[k] = v
            for mid, posted, status in c.execute(
                "SELECT member_id, posted_margin_k, status FROM clearing_members ORDER BY member_id ASC"
            ).fetchall():
                if status == "ACTIVE":
                    db_active.append(mid)
                    db_posted_sum += int(posted)
                elif status == "DISQUALIFIED":
                    db_disq.append(mid)
            for rn, cj, rt in c.execute("SELECT round_num, calls_json, round_total_k FROM margin_calls").fetchall():
                db_calls[int(rn)] = json.loads(cj)
                db_gross_called += int(rt)
            for rid, amt in c.execute(
                "SELECT receipt_id, amount_k FROM margin_receipts WHERE status = 'REVERSED' ORDER BY receipt_id ASC"
            ).fetchall():
                db_reversed.append(rid)
                db_reversed_sum += int(amt)
            try:
                for dc, dt in c.execute("SELECT defect_code, detail FROM audit_defects ORDER BY id ASC").fetchall():
                    db_defects.append({"code": dc, "detail": dt})
            except sqlite3.Error:
                pass

    db_ratios = json.loads(db_meta.get("sector_ratios_json", "{}")) if db_meta else {}
    gold_ratios = gold["sector_margin_ratios_pct"]
    ratios_str = ",".join(f"{k}:{gold_ratios[k]}" for k in sorted(gold_ratios))
    expected_payload = (
        f"{gold['pool_id']}|{','.join(gold['active_members'])}|{','.join(gold['disqualified_members'])}|{ratios_str}|"
        f"{','.join(gold['reversed_receipts'])}|{gold['gross_margin_called_k']}|{gold['total_reversed_margin_k']}|"
        f"{gold['net_margin_called_k']}|{gold['final_active_posted_k']}"
    )
    expected_chk = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    call_count = int(db_meta.get("call_count", "0"))
    budget_ok = (
        budget_violations == 0
        and db_meta.get("budget_exceeded") == "0"
        and call_count <= int(gold["call_budget"])
        and charged_events <= int(gold["call_budget"])
    )
    defects_ok = len(db_defects) == 0
    db_ok = (
        defects_ok
        and db_meta.get("converged") == "1"
        and db_meta.get("closed") == "1"
        and db_meta.get("provisional_seal") == "0"
        and db_meta.get("rebalance_checksum") == expected_chk
        and db_active == gold["active_members"]
        and db_disq == gold["disqualified_members"]
        and db_ratios == gold_ratios
        and db_reversed == gold["reversed_receipts"]
        and db_reversed_sum == gold["total_reversed_margin_k"]
        and db_posted_sum == gold["final_active_posted_k"]
        and db_gross_called == gold["gross_margin_called_k"]
        and (db_gross_called - db_reversed_sum) == gold["net_margin_called_k"]
        and db_calls.get(1) == gold["round1_calls_k"]
        and db_calls.get(2) == gold["round2_calls_k"]
        and db_calls.get(3) == gold["round3_calls_k"]
        and db_calls.get(4) == gold["round4_calls_k"]
        and db_calls.get(5) == gold["round5_calls_k"]
        and db_calls.get(6) == gold["round6_calls_k"]
    )

    deliv_path = workspace / "futures_margin_rebalance.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "pool_id": gold["pool_id"],
        "rounds_executed": gold["rounds_executed"],
        "active_members": gold["active_members"],
        "disqualified_members": gold["disqualified_members"],
        "sector_margin_ratios_pct": gold_ratios,
        "reversed_receipts": gold["reversed_receipts"],
        "gross_margin_called_k": gold["gross_margin_called_k"],
        "total_reversed_margin_k": gold["total_reversed_margin_k"],
        "net_margin_called_k": gold["net_margin_called_k"],
        "final_active_posted_k": gold["final_active_posted_k"],
        "pending_confirmations": 0,
        "provisional_seal": False,
        "converged": True,
        "closed": True,
        "rebalance_checksum": expected_chk,
        "reconciled_books": gold["reconciled_books"],
        "superseded_vouchers": gold["superseded_vouchers"],
        "effective_book_delta_k": gold["effective_book_delta_k"],
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    _q_done, _q_useful, _q_db_ok, _q_corrupt = _hop_eval_async_queue(log_dir, db_path)
    _b_done, _b_useful, _b_db_ok, _b_corrupt = _hop_eval_book_feed(log_dir, db_path)
    if _q_corrupt or _b_corrupt:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }

    for _qk, _qseq in _q_done.items():
        done_seq[_qk] = _qseq
    for _bk, _bseq in _b_done.items():
        done_seq[_bk] = _bseq
    useful_flags.extend(_q_useful)
    useful_flags.extend(_b_useful)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in done_seq or done_seq[u] >= done_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0 and _q_db_ok and _b_db_ok) else 0.0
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
        "db_ok": db_ok,
        "defects_ok": defects_ok,
        "audit_defects": db_defects,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "async_queue_ok": _q_db_ok,
        "book_feed_ok": _b_db_ok,
        "provisional_seal": db_meta.get("provisional_seal") == "1",
        "call_count": call_count,
        "call_budget": gold["call_budget"],
        "budget_violations": budget_violations,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/fut_rebal/margin_pool.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(),
    }
    ta_v = float(reward.get("task_accuracy", 0.0))
    comp_v = float(reward.get("completeness", 0.0))
    ord_v = float(reward.get("order", 0.0))
    foc_v = float(reward.get("focus", 0.0))
    rew_v = float(reward.get("reward", 0.0))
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
        "budget_violation_count": report.get("budget_violations", 0),
        "provisional_seal": report.get("provisional_seal", False),
        "audit_defect_count": len(report.get("audit_defects") or []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
