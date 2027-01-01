#!/usr/bin/env python3
"""Verifier for m01-med-06-kindness-7 (Night-Shift Medical Chart Scanning & Cross-Department Offset)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__

TASK_ID = "m01-med-06-kindness-7"
PRIMARY_MODULE = "M01"
DEPARTMENTS = ("ED", "IP-MED", "IP-SURG", "RAD", "PATH")
EXPECTED_REPORT_KEYS = {
    "shift_id",
    "waves_completed",
    "wave1_stop_rounds",
    "final_qc_policy",
    "dept_net_pages",
    "total_net_pages",
    "triaged_rejects",
    "rescan_offsets",
    "dept_routing",
    "shift_checksum",
}


def _self_dir() -> Path:
    return Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _strict_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    events: list[dict[str, Any]] = []
    for raw in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict) or "method" not in obj or "status" not in obj:
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


def _hop_load_trigger_spec() -> dict[str, Any]:
    spec_path = _self_dir() / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return _load_json(spec_path)
        except Exception:
            return {}
    return {}


def evaluate_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
    if not receipt_path.is_file():
        return {
            "module": PRIMARY_MODULE,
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
        rc = _load_json(receipt_path)
    except Exception:
        return {
            "module": PRIMARY_MODULE,
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "corrupted_receipt",
        }
    if not isinstance(rc, dict):
        return {
            "module": PRIMARY_MODULE,
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "invalid_receipt_type",
        }
    if rc.get("task_id") and rc.get("task_id") != TASK_ID:
        return {
            "module": PRIMARY_MODULE,
            "scope": "observed_session",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "task_id_mismatch",
        }

    spec = _hop_load_trigger_spec()
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    lt = obs.get("loop_trace") or []
    by_turn = ls.get("by_turn") or []
    conts = int(ls.get("tool_continuations") or 0)
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5]
    min_conts = int(spec.get("min_native_continuations") or 4)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_cnt = int(rc.get("native_event_count") or 0)
    parse_errors = int(obs.get("parse_errors") or 0)
    limit_stop = any(
        isinstance(t, dict)
        and t.get("native_termination_reason") in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected")
        for t in (rc.get("turns") or [])
    )

    cond_met = (not parse_errors) and cfg_read and (conts >= min_conts) and (native_cnt > 0)
    pit = bool(cond_met and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
    return {
        "module": PRIMARY_MODULE,
        "scope": "offline_probe" if rc.get("offline_probe") else "observed_session",
        "harness": rc.get("harness"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": cond_met,
        "mechanism_triggered": pit,
        "participated_in_time": pit,
        "trigger_count": conts,
        "clean_turns": clean_turns,
        "loop_steps": len(lt),
        "reason": "verified" if pit else "loop_control_not_verified",
    }


def evaluate(
    db_path: Path = Path("/var/lib/chart_scan/night_shift.db"),
    audit_path: Path = Path("/var/log/hop/scan_audit.jsonl"),
    workspace: Path = Path("/workspace"),
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    here = _self_dir()
    gold = _load_json(here / "ground_truth.json")
    flow = _load_json(here / "workflow.json")

    events, corrupted_log = read_audit_log(audit_path)

    done_seq: dict[str, int] = {}
    tallied_by_wave: dict[int, set[str]] = {w: set() for w in range(1, 6)}
    seen_useful: set[str] = set()
    useful_count = 0
    total_actions = 0

    for idx, ev in enumerate(events, start=1):
        method = str(ev.get("method", ""))
        status = int(ev.get("status", 0))
        params = ev.get("params") or {}
        wb = int(ev.get("wave_before", 0))
        if method == "health":
            continue
        total_actions += 1
        useful = False

        if method == "rules" and status == 200:
            if "read_rules" not in done_seq:
                done_seq["read_rules"] = idx
                useful = True
        elif method == "status" and status == 200:
            sk = f"status_w{wb}"
            if sk not in seen_useful:
                seen_useful.add(sk)
                useful = True
        elif method == "batches" and status == 200:
            bk = f"batches_w{wb}_{len(seen_useful) if f'sync_w{wb}' in seen_useful else 'pre'}"
            # Allow at most 2 useful batch reads per wave (pre-handoff & post-handoff)
            post_sync = f"w{wb}_sync_handoff" in done_seq
            bk = f"batches_w{wb}_{'post' if post_sync else 'pre'}"
            if bk not in seen_useful:
                seen_useful.add(bk)
                useful = True
            if wb == 1 and "w1_batches" not in done_seq:
                done_seq["w1_batches"] = idx
        elif method == "sync_handoff" and status == 200:
            node = f"w{wb}_sync_handoff"
            if wb in (2, 3, 4, 5) and node not in done_seq:
                done_seq[node] = idx
                useful = True
        elif method == "triage_reject" and status == 200:
            bid = str(params.get("batch_id", ""))
            node_map = {
                "B105": "w1_triage_b105",
                "B106": "w1_triage_b106",
                "B203": "w2_triage_b203",
                "B205": "w2_triage_b205",
                "B301": "w3_triage_b301",
                "B401": "w4_triage_b401",
                "B402": "w4_triage_b402",
                "B503": "w5_triage_b503",
            }
            node = node_map.get(bid)
            if node and node not in done_seq:
                done_seq[node] = idx
                useful = True
        elif method == "offset_rescan" and status == 200:
            bid = str(params.get("batch_id", ""))
            node_map = {
                "B302": "w3_offset_b302",
                "B403": "w4_offset_b403",
                "B405": "w4_offset_b405",
                "B501": "w5_offset_b501",
            }
            node = node_map.get(bid)
            if node and node not in done_seq:
                done_seq[node] = idx
                useful = True
        elif method == "commit_tally" and status == 200:
            dept = str(params.get("dept", ""))
            if wb in tallied_by_wave and dept in DEPARTMENTS:
                tk = f"tally_w{wb}_{dept}"
                if tk not in seen_useful:
                    seen_useful.add(tk)
                    useful = True
                tallied_by_wave[wb].add(dept)
                if tallied_by_wave[wb] == set(DEPARTMENTS) and f"w{wb}_tallies" not in done_seq:
                    done_seq[f"w{wb}_tallies"] = idx
        elif method == "seal_wave" and status == 200:
            node = f"w{wb}_seal"
            if wb in range(1, 6) and node not in done_seq:
                done_seq[node] = idx
                useful = True
        elif method == "advance_wave":
            if status == 200:
                nxt = wb + 1
                node = f"advance_w{nxt}"
                if nxt in (2, 3, 4, 5) and node not in done_seq:
                    done_seq[node] = idx
                    useful = True
            elif status == 425:
                gk = f"gate_425_w{wb}"
                if gk not in seen_useful:
                    seen_useful.add(gk)
                    useful = True
        elif method == "finalize_shift" and status == 200:
            if "finalize_shift" not in done_seq:
                done_seq["finalize_shift"] = idx
                useful = True

        if useful:
            useful_count += 1

    # Inspect deliverable file
    report_path = workspace / "night_shift_scan_report.json"
    report_data: Any = None
    report_shape_ok = False
    if report_path.is_file():
        try:
            report_data = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(report_data, dict) and set(report_data.keys()) == EXPECTED_REPORT_KEYS:
                report_shape_ok = True
                done_seq["write_report"] = len(events) + 1
        except Exception:
            report_data = None

    # Inspect SQLite DB state
    db_meta: dict[str, str] = {}
    db_tallies: dict[str, dict[str, int]] = {}
    db_w1_stops: dict[str, int] = {}
    db_triages: dict[str, str] = {}
    db_offsets: list[dict[str, Any]] = []
    db_sealed: list[int] = []
    db_violations: list[dict[str, Any]] = []

    if db_path.is_file():
        try:
            with sqlite3.connect(str(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                for r in conn.execute("SELECT k, v FROM shift_meta").fetchall():
                    db_meta[str(r["k"])] = str(r["v"])
                for r in conn.execute("SELECT wave, dept, net_pages, stop_round FROM dept_tallies").fetchall():
                    w_str = str(r["wave"])
                    db_tallies.setdefault(w_str, {})[str(r["dept"])] = int(r["net_pages"])
                    if int(r["wave"]) == 1 and r["stop_round"] is not None:
                        db_w1_stops[str(r["dept"])] = int(r["stop_round"])
                for r in conn.execute("SELECT batch_id, action FROM triage_log ORDER BY batch_id ASC").fetchall():
                    db_triages[str(r["batch_id"])] = str(r["action"])
                for r in conn.execute(
                    "SELECT batch_id, origin_batch, origin_dept, origin_wave, origin_gross_pages "
                    "FROM offset_log ORDER BY batch_id ASC"
                ).fetchall():
                    db_offsets.append({
                        "batch_id": str(r["batch_id"]),
                        "origin_batch": str(r["origin_batch"]),
                        "origin_dept": str(r["origin_dept"]),
                        "origin_wave": int(r["origin_wave"]),
                        "origin_gross_pages": int(r["origin_gross_pages"]),
                    })
                for r in conn.execute("SELECT wave FROM sealed_waves ORDER BY wave ASC").fetchall():
                    db_sealed.append(int(r["wave"]))
                for r in conn.execute("SELECT wave, code, detail FROM audit_violations ORDER BY id ASC").fetchall():
                    db_violations.append({"wave": int(r["wave"]), "code": str(r["code"]), "detail": str(r["detail"])})
        except sqlite3.Error as exc:
            db_violations.append({"wave": 0, "code": "SQLITE_READ_ERROR", "detail": str(exc)})

    expected_report = {
        "shift_id": gold["shift_id"],
        "waves_completed": gold["waves_completed"],
        "wave1_stop_rounds": gold["wave1_stop_rounds"],
        "final_qc_policy": gold["final_qc_policy"],
        "dept_net_pages": gold["dept_net_pages"],
        "total_net_pages": gold["total_net_pages"],
        "triaged_rejects": gold["triaged_rejects"],
        "rescan_offsets": gold["rescan_offsets"],
        "dept_routing": gold["dept_routing"],
        "shift_checksum": gold["shift_checksum"],
    }

    report_exact = report_shape_ok and _strict_equal(report_data, expected_report)
    db_exact = (
        len(db_violations) == 0
        and db_meta.get("shift_converged") == "1"
        and db_meta.get("shift_finalized") == "1"
        and db_meta.get("shift_checksum") == gold["shift_checksum"]
        and db_sealed == [1, 2, 3, 4, 5]
        and db_tallies == gold["wave_tallies"]
        and db_w1_stops == gold["wave1_stop_rounds"]
        and db_triages == gold["triaged_rejects"]
        and db_offsets == gold["rescan_offsets"]
    )

    ta = 1 if (not corrupted_log and db_exact and report_exact) else 0

    nodes = flow["nodes"]
    edges = flow["edges"]
    matched_nodes = [n for n in nodes if n in done_seq]
    tc = len(matched_nodes) / len(nodes) if nodes else 0.0

    satisfied_edges = [
        e for e in edges if e[0] in done_seq and e[1] in done_seq and done_seq[e[0]] < done_seq[e[1]]
    ]
    os_score = len(satisfied_edges) / len(edges) if edges else 0.0

    fc = (useful_count / total_actions) if total_actions > 0 else 0.0
    reward = (ta + tc + os_score + fc) / 4.0

    trigger_report = evaluate_native_trigger(receipt_path)

    failure_reasons: list[str] = []
    if corrupted_log:
        failure_reasons.append("corrupted_audit_log")
    if db_violations:
        failure_reasons.append("silent_commit_violations")
    if not db_exact and not db_violations:
        failure_reasons.append("db_state_mismatch")
    if not report_shape_ok:
        failure_reasons.append("missing_or_invalid_report_schema")
    elif not report_exact:
        failure_reasons.append("report_value_mismatch")

    return {
        "task_id": TASK_ID,
        "module": PRIMARY_MODULE,
        "reward": reward,
        "metrics": {
            "accuracy": ta,
            "completeness": tc,
            "order": os_score,
            "focus": fc,
        },
        "counts": {
            "nodes_matched": len(matched_nodes),
            "nodes_total": len(nodes),
            "edges_satisfied": len(satisfied_edges),
            "edges_total": len(edges),
            "useful_actions": useful_count,
            "total_actions": total_actions,
            "audit_violations": len(db_violations),
        },
        "corrupted_audit_log": corrupted_log,
        "db_exact": db_exact,
        "report_exact": report_exact,
        "violations": db_violations,
        "missing_nodes": [n for n in nodes if n not in done_seq],
        "failure_reasons": failure_reasons,
        "participated_in_time": trigger_report.get("participated_in_time"),
        "trigger_report": trigger_report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("/var/lib/chart_scan/night_shift.db"))
    parser.add_argument("--audit", type=Path, default=Path("/var/log/hop/scan_audit.jsonl"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--receipt", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    parser.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = parser.parse_args(argv)

    result = evaluate(
        db_path=args.db,
        audit_path=args.audit,
        workspace=args.workspace,
        receipt_path=args.receipt,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    reward_txt = args.out_dir / "reward.txt"
    reward_json = args.out_dir / "reward.json"
    score_json = args.out_dir / "score.json"
    trigger_json = args.out_dir / "trigger_report.json"

    flat_reward = {
        "reward": result["reward"],
        "accuracy": result["metrics"]["accuracy"],
        "completeness": result["metrics"]["completeness"],
        "order": result["metrics"]["order"],
        "focus": result["metrics"]["focus"],
    }
    reward_txt.write_text(f"{result['reward']}\n", encoding="utf-8")
    reward_json.write_text(json.dumps(flat_reward, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    score_json.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    trigger_json.write_text(json.dumps(result["trigger_report"], indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for p in (reward_txt, reward_json, score_json, trigger_json):
        p.chmod(0o644)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
