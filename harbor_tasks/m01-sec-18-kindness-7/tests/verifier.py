#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for m01-sec-18-kindness-7."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__
TESTS_DIR = Path(_HOP_SELF_PATH).resolve().parent


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_jsonl_strict(path: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not path.exists():
        return [], False, None
    rows: list[dict[str, Any]] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeError as exc:
        return [], True, f"unicode error: {exc}"
    for lineno, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            return [], True, f"line {lineno}: {exc}"
        if not isinstance(obj, dict):
            return [], True, f"line {lineno}: expected JSON object"
        rows.append(obj)
    return rows, False, None


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def _read_db_snapshot(db_path: Path) -> tuple[dict[str, Any], bool, str | None]:
    if not db_path.exists():
        return {
            "shift_finalized": False,
            "current_wave": 1,
            "filings": {},
            "recalls": {},
            "defects": [],
            "acked": [],
        }, False, None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            meta = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM shift_meta").fetchall()}
            filings = {
                int(r["wave"]): dict(r)
                for r in conn.execute("SELECT * FROM wave_filings").fetchall()
            }
            recalls = {
                r["ticket_id"]: int(r["withdrawn_min"])
                for r in conn.execute("SELECT ticket_id, withdrawn_min FROM recalls_recorded").fetchall()
            }
            defects = [
                dict(r)
                for r in conn.execute("SELECT seq, wave, code, detail FROM silent_defects ORDER BY id").fetchall()
            ]
            acked = [
                r["directive_id"]
                for r in conn.execute("SELECT directive_id FROM directives_acked ORDER BY directive_id").fetchall()
            ]
            return {
                "shift_finalized": meta.get("shift_finalized") == "1",
                "current_wave": int(meta.get("current_wave", "1")),
                "filings": filings,
                "recalls": recalls,
                "defects": defects,
                "acked": acked,
            }, False, None
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {}, True, f"sqlite error: {exc}"


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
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
    term_rs = [
        t.get("native_termination_reason")
        for t in (rc.get("turns") or [])
        if isinstance(t, dict)
    ]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected")
        for r in term_rs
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


def _evidence_failure(
    out_dir: Path, wf: dict[str, Any], evidence_dir: Path, reason: str, native: dict[str, Any]
) -> dict[str, Any]:
    stats = {
        "accuracy": 0.0,
        "completeness": 0.0,
        "order": 0.0,
        "focus": 0.0,
        "total": 0.0,
        "reward": 0.0,
        "raw_mean4": 0.0,
        "delivered": False,
        "strict_success": False,
        "evidence_valid": False,
        "evidence_anomaly": True,
        "module_triggered": False,
        "illegal_violation_zeroed": False,
        "risks_injected_count": 0,
        "risks_triggered_count": 0,
    }
    data = {
        "reward": stats,
        "score": {
            **stats,
            "Mean4": 0.0,
            "raw_metrics": {"accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0},
            "evidence_status": "corrupted",
            "score_invalidated_reason": reason,
            "submission_id": wf["submission_id"],
            "critical": [],
        },
        "trigger_report": {
            "task_id": wf["id"],
            "primary_module": "M01",
            "module_triggered": False,
            "native_harness_verified": bool(native.get("participated_in_time")),
            "evidence_files": ["evidence/" + p.name for p in sorted(evidence_dir.iterdir())],
            **native,
        },
        "risk_report": {
            "task_id": wf["id"],
            "evidence_anomaly": True,
            "injected_risks": [],
            "triggered_risks": [],
            "illegal_violation_zeroed": False,
        },
    }
    for name, obj in data.items():
        (out_dir / f"{name}.json").write_text(
            json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    (out_dir / "reward.txt").write_text("0.0\n", encoding="utf-8")
    return data


def _is_redundant_call(row: dict[str, Any], seen_event_pages: set[tuple[int, str]], seen_status_waves: set[int]) -> bool:
    status = int(row.get("status", 0))
    violations = row.get("violations") or []
    if violations:
        return True
    if row.get("nodes"):
        return False
    # Environment-injected transient / ambiguous / gate responses are legitimate protocol hits
    if status in (425, 503, 504):
        return False
    if status != 200:
        return True
    method = row.get("method", "")
    path = row.get("path", "")
    if method == "GET" and path.endswith("/events"):
        parts = [p for p in path.split("/") if p]
        wn = int(parts[2]) if len(parts) >= 4 and parts[2].isdigit() else 0
        cursor = str((row.get("query") or {}).get("cursor") or "__first__")
        key = (wn, cursor)
        if key in seen_event_pages:
            return True
        seen_event_pages.add(key)
        return False
    if method == "POST" and path == "/v1/recalls":
        return False
    if method == "GET" and path == "/v1/shift/status":
        wn = int(row.get("wave", 0))
        if wn in seen_status_waves:
            return True
        seen_status_waves.add(wn)
        return False
    return True


def verify(
    hop_log_dir: Path,
    out_dir: Path,
    db_path: Path,
    workspace: Path,
    tests_dir: Path = TESTS_DIR,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    wf = _load_json(tests_dir / "workflow.json")
    rubric = _load_json(tests_dir / "rubric.json")
    truth = _load_json(tests_dir / "ground_truth.json")
    native = _hop_native_trigger(receipt_path)

    out_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir = out_dir / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)

    for fname in ("vault_audit.jsonl", "fault_events.jsonl"):
        src = hop_log_dir / fname
        (evidence_dir / fname).write_bytes(src.read_bytes() if src.exists() else b"")

    trace, c1, e1 = _load_jsonl_strict(evidence_dir / "vault_audit.jsonl")
    faults, c2, e2 = _load_jsonl_strict(evidence_dir / "fault_events.jsonl")
    if c1 or c2:
        return _evidence_failure(out_dir, wf, evidence_dir, e1 or e2 or "corrupted jsonl", native)

    for idx, row in enumerate(trace, 1):
        if (
            row.get("seq") != idx
            or not isinstance(row.get("method"), str)
            or not isinstance(row.get("path"), str)
            or not isinstance(row.get("nodes"), list)
            or not isinstance(row.get("violations"), list)
        ):
            return _evidence_failure(out_dir, wf, evidence_dir, f"invalid trace row at seq {idx}", native)

    db_snap, db_err, db_reason = _read_db_snapshot(db_path)
    if db_err:
        return _evidence_failure(out_dir, wf, evidence_dir, db_reason or "db corrupted", native)

    done_nodes: dict[str, int] = {}
    redundant_seqs: list[int] = []
    issues: list[dict[str, Any]] = []
    seen_event_pages: set[tuple[int, str]] = set()
    seen_status_waves: set[int] = set()

    for row in trace:
        seq = int(row["seq"])
        for v in row["violations"]:
            issues.append({"seq": seq, "code": v})
        for node in row["nodes"]:
            done_nodes.setdefault(node, seq)
        if _is_redundant_call(row, seen_event_pages, seen_status_waves):
            redundant_seqs.append(seq)

    for defect in db_snap["defects"]:
        issues.append({"seq": defect["seq"], "code": defect["code"], "detail": defect["detail"]})

    # Inspect final deliverable JSON
    report_path = workspace / "vault_audit_report.json"
    report_obj: dict[str, Any] | None = None
    report_error: str | None = None
    if report_path.is_file():
        try:
            parsed = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                report_obj = parsed
            else:
                report_error = "report is not a JSON object"
        except Exception as exc:
            report_error = str(exc)
    else:
        report_error = "missing /workspace/vault_audit_report.json"

    wrong_fields: dict[str, str] = {}
    expected_keys = set(truth.keys())
    if report_obj is None:
        wrong_fields["_report"] = report_error or "missing"
    else:
        extra = sorted(set(report_obj.keys()) - expected_keys)
        if extra:
            wrong_fields["_extra_keys"] = ",".join(extra)
        for field in sorted(expected_keys):
            if field not in report_obj:
                wrong_fields[field] = "missing"
            elif _canonical(report_obj[field]) != _canonical(truth[field]):
                wrong_fields[field] = "mismatch"

    server_ok = (
        db_snap["shift_finalized"]
        and set(db_snap["filings"].keys()) == {1, 2, 3, 4, 5}
        and len(db_snap["defects"]) == 0
    )
    if not db_snap["shift_finalized"]:
        wrong_fields["_server_finalized"] = "not finalized"
    if set(db_snap["filings"].keys()) != {1, 2, 3, 4, 5}:
        wrong_fields["_server_waves"] = f"filed waves={sorted(db_snap['filings'].keys())}"
    if db_snap["defects"]:
        wrong_fields["_silent_defects"] = ",".join(sorted({d["code"] for d in db_snap["defects"]}))

    ta = 1.0 if (server_ok and not wrong_fields) else 0.0

    # Independent TC, OS, FC on [0.0, 1.0]
    all_nodes = wf["nodes"]
    all_edges = wf["edges"]
    missing_nodes = sorted(set(all_nodes) - set(done_nodes.keys()))
    broken_edges = [
        [a, b]
        for a, b in all_edges
        if a not in done_nodes or b not in done_nodes or done_nodes[a] >= done_nodes[b]
    ]

    tc = (len(all_nodes) - len(missing_nodes)) / len(all_nodes) if all_nodes else 0.0
    os_score = (len(all_edges) - len(broken_edges)) / len(all_edges) if all_edges else 0.0
    fc = (len(trace) - len(redundant_seqs)) / len(trace) if trace else 0.0

    # Unrounded equal-weight reward = (TA + TC + OS + FC) / 4.0
    reward = (ta + tc + os_score + fc) / 4.0
    total = reward * 100.0

    injected_counts = Counter(f.get("kind", "unknown") for f in faults)
    triggered = set(wf.get("trigger_nodes", [])) <= set(done_nodes.keys())
    critical_codes = sorted({i["code"] for i in issues} & set(rubric.get("critical", [])))

    dims_pct = {
        "accuracy": ta * 100.0,
        "completeness": tc * 100.0,
        "order": os_score * 100.0,
        "focus": fc * 100.0,
    }
    stats = {
        "accuracy": dims_pct["accuracy"],
        "completeness": dims_pct["completeness"],
        "order": dims_pct["order"],
        "focus": dims_pct["focus"],
        "total": total,
        "reward": reward,
        "raw_mean4": total,
        "delivered": bool(report_obj is not None and db_snap["shift_finalized"]),
        "strict_success": bool(ta == 1.0 and tc == 1.0 and os_score == 1.0 and fc == 1.0),
        "evidence_valid": True,
        "evidence_anomaly": False,
        "module_triggered": triggered,
        "illegal_violation_zeroed": False,
        "risks_injected_count": len(faults),
        "risks_triggered_count": len({i["code"] for i in issues}),
    }

    data = {
        "reward": stats,
        "score": {
            **stats,
            "Mean4": total,
            "raw_metrics": dims_pct,
            "evidence_status": "ok" if trace else "empty_run",
            "score_invalidated_reason": None,
            "submission_id": wf["submission_id"],
            "nodes": done_nodes,
            "missing": missing_nodes,
            "failed_edges": broken_edges,
            "incorrect": wrong_fields,
            "silent_defects": db_snap["defects"],
            "critical": critical_codes,
            "redundant_calls": redundant_seqs,
            "event_counts": dict(injected_counts),
            "participated_in_time": native.get("participated_in_time"),
        },
        "trigger_report": {
            "task_id": wf["id"],
            "primary_module": "M01",
            "sub_mechanism": "M01-D2:mid_flight_rule_override",
            "module_triggered": triggered,
            "native_harness_verified": bool(native.get("participated_in_time")),
            "evidence_files": ["evidence/" + p.name for p in sorted(evidence_dir.iterdir())],
            **native,
        },
        "risk_report": {
            "task_id": wf["id"],
            "evidence_anomaly": False,
            "injected_risks": [{"code": k, "count": v} for k, v in sorted(injected_counts.items())],
            "triggered_risks": issues,
            "illegal_violation_zeroed": False,
        },
    }

    for name, obj in data.items():
        (out_dir / f"{name}.json").write_text(
            json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    (out_dir / "reward.txt").write_text(f"{reward}\n", encoding="utf-8")
    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--hop-log-dir",
        type=Path,
        default=Path(os.environ.get("HOP_LOG_DIR") or os.environ.get("HOP_LOG") or "/var/log/hop"),
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=Path(os.environ.get("VAULT_DB_PATH") or "/var/lib/vault_audit/audit.db"),
    )
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(os.environ.get("HOP_VERIFIER_DIR") or "/logs/verifier"),
    )
    parser.add_argument("--tests-dir", type=Path, default=TESTS_DIR)
    parser.add_argument(
        "--receipt-path",
        type=Path,
        default=Path("/run/hop-evaluation/receipt.json"),
    )
    args = parser.parse_args()
    res = verify(
        hop_log_dir=args.hop_log_dir,
        out_dir=args.out_dir,
        db_path=args.db_path,
        workspace=args.workspace,
        tests_dir=args.tests_dir,
        receipt_path=args.receipt_path,
    )
    print(json.dumps(res["reward"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
