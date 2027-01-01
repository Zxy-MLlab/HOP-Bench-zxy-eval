#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for m01-fin-14-fyzev (HTTP + hash-chained WAL NDJSON)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_HOP_SELF_PATH = __file__
GENESIS_HASH = "0" * 64


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl_strict(path: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not path.exists():
        return [], False, None
    out: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                return [], True, f"{path.name} line {line_no}: not_object"
            out.append(obj)
        except Exception as exc:
            return [], True, f"{path.name} line {line_no}: {exc}"
    return out, False, None


def verify_wal_chain(wal_path: Path) -> tuple[bool, int, str, str | None]:
    if not wal_path.exists():
        return False, 0, GENESIS_HASH, "wal_file_missing"
    prev_hash = GENESIS_HASH
    count = 0
    for line_no, raw in enumerate(wal_path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            frame = json.loads(raw)
        except Exception as exc:
            return False, count, prev_hash, f"wal line {line_no}: {exc}"
        if not isinstance(frame, dict):
            return False, count, prev_hash, f"wal line {line_no}: not_object"
        seq = frame.get("seq")
        ts = frame.get("ts")
        op = frame.get("op")
        payload = frame.get("payload")
        f_prev = frame.get("prev_hash")
        f_hash = frame.get("entry_hash")
        if seq != count + 1 or not isinstance(ts, str) or not isinstance(op, str) or not isinstance(payload, dict):
            return False, count, prev_hash, f"wal line {line_no}: malformed_header"
        if f_prev != prev_hash:
            return False, count, prev_hash, f"wal line {line_no}: prev_hash_mismatch"
        canonical = json.dumps({"seq": seq, "ts": ts, "op": op, "payload": payload}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256()
        digest.update(prev_hash.encode("ascii"))
        digest.update(b"|")
        digest.update(canonical)
        if f_hash != digest.hexdigest():
            return False, count, prev_hash, f"wal line {line_no}: entry_hash_mismatch"
        prev_hash = f_hash
        count += 1
    return True, count, prev_hash, None


def read_wal_state(wal_dir: Path) -> tuple[dict[str, Any], bool, str | None]:
    wal_path = wal_dir / "ledger.wal.ndjson"
    state_path = wal_dir / "state.json"
    if not wal_path.exists() and not state_path.exists():
        return {}, False, None
    wal_ok, wal_count, wal_head, wal_err = verify_wal_chain(wal_path)
    if not wal_ok:
        return {}, True, wal_err
    if not state_path.exists():
        return {}, True, "state_json_missing"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return {}, True, "state_json_not_object"
    except Exception as exc:
        return {}, True, f"state_json_invalid: {exc}"
    if state.get("wal_entries") != wal_count or state.get("wal_head_hash") != wal_head:
        return {}, True, "state_wal_head_mismatch"
    return state, False, None


def _native_trigger(task_id: str, receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict[str, Any]:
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
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3, 4, 5]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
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


def assess(
    tests_dir: Path,
    hop_log_dir: Path,
    wal_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-fin-14-fyzev")

    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    state, c3, e3 = read_wal_state(wal_dir)

    rp = workspace / "grants_settlement_report.json"
    rep: Any = None
    rep_err: str | None = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    if c1 or c2 or c3:
        err_msg = e1 or e2 or e3
        return {
            "score": {
                "task_id": task_id,
                "primary_module": "M01",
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
                "log_error": err_msg,
            },
            "risk_report": {
                "task_id": task_id,
                "log_corrupted": True,
                "log_error": err_msg,
                "trace_violations": [],
                "state_risks": ["wal_or_log_corrupted"],
            },
            "trigger_report": {
                "task_id": task_id,
                "primary_module": "M01",
                "log_corrupted": True,
                "faults_injected_count": 0,
                "signals": {},
                **_native_trigger(task_id, receipt_path),
            },
        }

    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    seen: set[str] = set()
    r1_alloc: set[str] = set()
    r2_alloc: set[str] = set()
    r5_alloc: set[str] = set()
    kyc_polls = {"GR-106": 0, "GR-107": 0, "GR-111": 0, "GR-112": 0}
    kyc_lim = {"GR-106": 3, "GR-107": 3, "GR-111": 3, "GR-112": 2}
    cur_rnd_obs = 1

    for seq, ev in enumerate(events, 1):
        m = str(ev.get("method", ""))
        path = urlparse(str(ev.get("path", ""))).path.rstrip("/") or "/"
        st = int(ev.get("status_code", 0))
        resp = ev.get("response_body") or {}
        req_b = ev.get("request_body") or {}
        useful = False

        if m == "GET" and path in ("/api/pool", "/api/policy", "/api/grants") and st == 200:
            if path == "/api/pool" and isinstance(resp.get("round"), int):
                cur_rnd_obs = int(resp["round"])
            k = f"g:{path}:r{cur_rnd_obs}:{len(first)}"
            if k not in seen:
                seen.add(k)
                useful = True
        elif m == "GET" and path.startswith("/api/waves/") and path.endswith("/intake") and st == 200:
            parts = path.split("/")
            w_num = parts[3] if len(parts) >= 5 else ""
            k = f"intake:{w_num}"
            if k not in seen:
                seen.add(k)
                useful = True
            if w_num == "1" and "intake_r1" not in first:
                first["intake_r1"] = seq
            elif w_num == "2" and "intake_r2" not in first:
                first["intake_r2"] = seq
        elif m == "POST" and path == "/api/policy/ack" and st == 200:
            did = str(req_b.get("directive_id", resp.get("directive_id", "")))
            if did == "DIR-2026-02" and "ack_dir_p2" not in first:
                first["ack_dir_p2"] = seq
                useful = True
            elif did == "DIR-2026-03" and "ack_dir_p3" not in first:
                first["ack_dir_p3"] = seq
                useful = True
        elif m == "GET" and path.startswith("/api/grants/") and path.endswith("/kyc") and st == 200:
            gid = path.split("/")[3]
            if gid in kyc_polls:
                kyc_polls[gid] += 1
                if kyc_polls[gid] <= kyc_lim[gid]:
                    useful = True
                if gid == "GR-106" and resp.get("kyc_status") == "VERIFIED" and "clear_slow_kyc_gr106" not in first:
                    first["clear_slow_kyc_gr106"] = seq
                if gid == "GR-111" and resp.get("kyc_status") == "VERIFIED" and "clear_slow_kyc_gr111" not in first:
                    first["clear_slow_kyc_gr111"] = seq
            else:
                kk = f"kyc:{gid}"
                if kk not in seen:
                    seen.add(kk)
                    useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/allocate") and st == 200:
            gid = path.split("/")[3]
            tot_after = resp.get("allocated_usd")
            ak = f"alloc:{gid}:r{cur_rnd_obs}:{tot_after}"
            if ak not in seen:
                seen.add(ak)
                useful = True
            if "advance_to_r2" not in first and gid in ("GR-101", "GR-102", "GR-103", "GR-104"):
                r1_alloc.add(gid)
                if r1_alloc == {"GR-101", "GR-102", "GR-103", "GR-104"} and "alloc_r1_complete" not in first:
                    first["alloc_r1_complete"] = seq
            if "advance_to_r2" in first and "advance_to_r3" not in first and gid in ("GR-105", "GR-106"):
                r2_alloc.add(gid)
                if r2_alloc == {"GR-105", "GR-106"} and "alloc_r2_complete" not in first:
                    first["alloc_r2_complete"] = seq
            if "advance_to_r3" in first and "advance_to_r4" not in first and gid == "GR-108" and "alloc_gr108_r3" not in first:
                first["alloc_gr108_r3"] = seq
            if "advance_to_r4" in first and "advance_to_r5" not in first:
                if gid == "GR-103" and "topup_gr103_p3" not in first:
                    first["topup_gr103_p3"] = seq
                if gid == "GR-106" and "topup_gr106_p3" not in first:
                    first["topup_gr106_p3"] = seq
                if gid == "GR-110" and "alloc_gr110_r4" not in first:
                    first["alloc_gr110_r4"] = seq
            if "advance_to_r5" in first and gid in ("GR-111", "GR-113"):
                r5_alloc.add(gid)
                if r5_alloc == {"GR-111", "GR-113"} and "alloc_r5_complete" not in first:
                    first["alloc_r5_complete"] = seq
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/reduce") and st == 200:
            gid = path.split("/")[3]
            if "advance_to_r3" in first and "advance_to_r4" not in first:
                nm = {"GR-102": "reduce_gr102_p2", "GR-106": "reduce_gr106_p2"}.get(gid)
                if nm and nm not in first:
                    first[nm] = seq
                    useful = True
            elif "advance_to_r4" in first and "advance_to_r5" not in first:
                nm = {"GR-101": "reduce_gr101_p3", "GR-105": "reduce_gr105_p3"}.get(gid)
                if nm and nm not in first:
                    first[nm] = seq
                    useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/clawback") and st == 200:
            gid = path.split("/")[3]
            nm = {"GR-104": "clawback_gr104_p2", "GR-108": "clawback_gr108_r5"}.get(gid)
            if nm and nm not in first:
                first[nm] = seq
                useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/reject") and st == 200:
            gid = path.split("/")[3]
            if gid == "GR-109" and "reject_gr109_p2" not in first:
                first["reject_gr109_p2"] = seq
                useful = True
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/defer") and st == 200:
            gid = path.split("/")[3]
            nm = {"GR-107": "defer_gr107", "GR-112": "defer_gr112"}.get(gid)
            if nm and nm not in first:
                first[nm] = seq
                useful = True
        elif m == "POST" and path == "/api/rounds/advance":
            if st == 425:
                gk = f"gate425:r{resp.get('current_round', cur_rnd_obs)}"
                if gk not in seen:
                    seen.add(gk)
                    useful = True
            elif st == 200:
                new_rnd = resp.get("round")
                if new_rnd in (2, 3, 4, 5):
                    cur_rnd_obs = int(new_rnd)
                    nm = f"advance_to_r{new_rnd}"
                    if nm not in first:
                        first[nm] = seq
                        useful = True
        elif m == "POST" and path == "/api/rounds/finalize" and st == 200:
            if resp.get("finalized") is True and "advance_to_r5" in first and "finalize_settlement" not in first:
                first["finalize_settlement"] = seq
                useful = True

        calls.append({"seq": seq, "useful": useful})

    # State & WAL audit verification
    state_risks: list[str] = []
    trace_violations: list[dict[str, Any]] = list(state.get("violations") or [])
    grants_map: dict[str, dict[str, Any]] = state.get("grants") or {}
    snaps: dict[str, dict[str, int]] = state.get("round_snapshots") or {}

    if not state.get("finalized"):
        state_risks.append("not_finalized")
    if state.get("policy_version") != gold["final_policy_version"]:
        state_risks.append("wrong_final_policy_version")
    if sorted(state.get("acked_directives") or []) != gold["acked_directives"]:
        state_risks.append("missing_acked_directives")
    if state.get("pool_cap_usd") != gold["pool_cap_usd"]:
        state_risks.append("wrong_final_pool_cap")
    if trace_violations:
        state_risks.extend(sorted({f"wal_violation:{v.get('code')}" for v in trace_violations}))
    if snaps != gold["round_snapshots"]:
        state_risks.append("round_snapshots_mismatch")

    st_alloc = {gid: int(row["allocated_usd"]) for gid, row in grants_map.items() if int(row.get("allocated_usd", 0)) > 0}
    st_claw = sorted(gid for gid, row in grants_map.items() if row.get("status") == "CLAWED_BACK")
    st_rej = sorted(gid for gid, row in grants_map.items() if row.get("status") == "REJECTED")
    st_def = sorted(gid for gid, row in grants_map.items() if row.get("status") == "DEFERRED")

    if st_alloc != gold["allocated_grants"]:
        state_risks.append("final_allocations_mismatch")
    if st_claw != gold["clawed_back_grants"]:
        state_risks.append("clawed_back_mismatch")
    if st_rej != gold["rejected_grants"]:
        state_risks.append("rejected_mismatch")
    if st_def != gold["deferred_grants"]:
        state_risks.append("deferred_mismatch")

    g107 = grants_map.get("GR-107", {})
    g112 = grants_map.get("GR-112", {})
    if not (
        g107.get("defer_polls_at_action") == 3
        and g107.get("defer_kyc_status_at_action") == "PENDING_KYC"
        and g112.get("defer_polls_at_action") == 2
        and g112.get("defer_kyc_status_at_action") == "PENDING_KYC"
    ):
        state_risks.append("defer_poll_threshold_mismatch")

    db_ok = len(state_risks) == 0

    # Deliverable report verification
    rep_keys = {
        "final_policy_version",
        "acked_directives",
        "pool_cap_usd",
        "total_allocated_usd",
        "allocated_grants",
        "round_end_allocated_usd",
        "clawed_back_grants",
        "rejected_grants",
        "deferred_grants",
    }
    rep_valid = isinstance(rep, dict) and set(rep.keys()) == rep_keys
    rep_ok = False
    if rep_valid:
        rep_ok = (
            rep.get("final_policy_version") == gold["final_policy_version"]
            and isinstance(rep.get("acked_directives"), list)
            and sorted(str(x) for x in rep["acked_directives"]) == gold["acked_directives"]
            and rep.get("pool_cap_usd") == gold["pool_cap_usd"]
            and rep.get("total_allocated_usd") == gold["total_allocated_usd"]
            and rep.get("allocated_grants") == gold["allocated_grants"]
            and rep.get("round_end_allocated_usd") == gold["round_end_allocated_usd"]
            and isinstance(rep.get("clawed_back_grants"), list)
            and sorted(str(x) for x in rep["clawed_back_grants"]) == gold["clawed_back_grants"]
            and isinstance(rep.get("rejected_grants"), list)
            and sorted(str(x) for x in rep["rejected_grants"]) == gold["rejected_grants"]
            and isinstance(rep.get("deferred_grants"), list)
            and sorted(str(x) for x in rep["deferred_grants"]) == gold["deferred_grants"]
        )
        if not rep_ok:
            state_risks.append("report_content_mismatch")
    else:
        state_risks.append("report_missing_or_invalid_schema")

    task_passed = int(db_ok and rep_ok)
    ta = 1.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    tc = (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    os_score = (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    fc = (sum(1 for c in calls if c["useful"]) / len(calls)) if calls else 0.0
    reward = (ta + tc + os_score + fc) / 4.0

    acc = ta * 100.0
    comp = tc * 100.0
    order = os_score * 100.0
    focus = fc * 100.0
    mean4 = reward * 100.0

    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    native_trig = _native_trigger(task_id, receipt_path)

    return {
        "score": {
            "task_id": task_id,
            "primary_module": "M01",
            "task_passed": task_passed,
            "accuracy": acc,
            "completeness": comp,
            "order": order,
            "focus": focus,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(rep_valid and rep_err is None),
            "strict_success": int(rep_valid and rep_err is None and task_passed == 1 and tc == 1.0 and os_score == 1.0 and fc == 1.0),
            "log_corrupted": False,
            "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
        },
        "risk_report": {
            "task_id": task_id,
            "log_corrupted": False,
            "trace_violations": trace_violations,
            "state_risks": state_risks,
            "report_parse_error": rep_err,
        },
        "trigger_report": {
            "task_id": task_id,
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            "signals": signals,
            "all_m01_signals_verified": all(signals.values()),
            **native_trig,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hop-log-dir", type=Path, required=True)
    parser.add_argument("--wal-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--tests-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = parser.parse_args()

    res = assess(args.tests_dir, args.hop_log_dir, args.wal_dir, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for filename, key in [
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ]:
        (args.out_dir / filename).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
