"""Loopback HTTP service for Night-Shift Vault Emergency Key Overdue Audit.

Implements M01-D2 (mid-flight security directive override with retroactive loan
recalculation), Wave No-Replay Archiving (HTTP 410), Silent-Commit auditing,
ambiguous commit resolution (HTTP 504 + tx lookup), transient busy (HTTP 503),
and host-controlled multi-turn stage gating (HTTP 425).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from vault_store import VaultLedger

SERVICE_DIR = Path(__file__).resolve().parent
FIXTURE_PATH = SERVICE_DIR / "shift_fixture.json"


def _compute_expected_waves(fixture: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Precompute exact per-wave overdue tables, deltas, zone summaries, and recalls."""
    directives = {d["directive_id"]: d for d in fixture["directives"]}
    keys = fixture["keys"]
    loans: dict[str, dict[str, Any]] = {}
    prev_overdue: dict[str, int] = {}
    active_tickets: dict[str, str] = {}
    per_wave: dict[int, dict[str, Any]] = {}

    for wave_cfg in fixture["waves"]:
        wn = int(wave_cfg["wave"])
        horizon = int(wave_cfg["horizon_min"])
        offsets = wave_cfg["clock_offsets"]
        did = wave_cfg["directive_id"]
        d = directives[did]

        for page in wave_cfg["pages"]:
            for ev in page["events"]:
                lid = ev["loan_id"]
                act = ev["action"]
                if act == "CHECKOUT":
                    loans[lid] = {
                        "key_id": ev["key_id"],
                        "cabinet_id": ev["cabinet_id"],
                        "cab_checkout": int(ev["cab_minute"]),
                        "cab_return": None,
                        "dual_sign": bool(ev["dual_sign"]),
                        "ext": int(ev.get("approved_ext_min", 0)),
                    }
                elif act == "EXTEND":
                    loans[lid]["dual_sign"] = loans[lid]["dual_sign"] or bool(ev["dual_sign"])
                    loans[lid]["ext"] += int(ev.get("approved_ext_min", 0))
                elif act == "RETURN":
                    loans[lid]["cab_return"] = int(ev["cab_minute"])

        curr: dict[str, int] = {}
        for lid, rec in sorted(loans.items()):
            zone = keys[rec["key_id"]]["zone"]
            off = int(offsets[rec["cabinet_id"]])
            start = max(0, rec["cab_checkout"] - off)
            end = horizon if rec["cab_return"] is None else min(horizon, rec["cab_return"] - off)
            held = max(0, end - start)
            grace = int(d["zone_grace_min"][zone])
            ext = rec["ext"] if rec["dual_sign"] else 0
            penalty = 0 if rec["dual_sign"] else int(d["single_sign_penalty_min"])
            allowed = max(0, grace + ext - penalty)
            raw = max(0, held - allowed)
            ov = raw if raw >= int(d["min_reportable_min"]) else 0
            if ov > 0:
                curr[lid] = ov

        updates = {k: v for k, v in curr.items() if prev_overdue.get(k) != v}
        cleared = sorted(k for k in prev_overdue if k not in curr)
        expected_recalls: dict[str, int] = {}
        for lid in sorted(set(prev_overdue) & (set(cleared) | set(updates))):
            old_v = prev_overdue[lid]
            new_v = curr.get(lid, 0)
            if new_v < old_v:
                expected_recalls[active_tickets[lid]] = old_v - new_v

        for lid in updates:
            active_tickets[lid] = f"TKT-W{wn}-{lid}"
        for lid in cleared:
            active_tickets.pop(lid, None)

        zone_summary: dict[str, dict[str, int]] = {}
        for lid, ov in curr.items():
            z = keys[loans[lid]["key_id"]]["zone"]
            zrec = zone_summary.setdefault(
                z, {"overdue_loan_count": 0, "total_overdue_min": 0, "max_loan_overdue_min": 0}
            )
            zrec["overdue_loan_count"] += 1
            zrec["total_overdue_min"] += ov
            zrec["max_loan_overdue_min"] = max(zrec["max_loan_overdue_min"], ov)

        per_wave[wn] = {
            "directive_id": did,
            "active_overdue": dict(curr),
            "updates": updates,
            "cleared": cleared,
            "zone_summary": zone_summary,
            "expected_recalls": expected_recalls,
        }
        prev_overdue = curr

    return per_wave


class VaultAuditEngine:
    """Core business state machine for the 5-wave vault emergency key audit."""

    def __init__(self, ledger: VaultLedger, log_dir: Path, gate_dir: Path) -> None:
        self.ledger = ledger
        self.log_dir = log_dir
        self.gate_dir = gate_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        self.directives = {d["directive_id"]: d for d in self.fixture["directives"]}
        self.waves = {int(w["wave"]): w for w in self.fixture["waves"]}
        self.expected = _compute_expected_waves(self.fixture)
        self.known_loans = {
            ev["loan_id"]
            for w in self.fixture["waves"]
            for pg in w["pages"]
            for ev in pg["events"]
        }
        self._lock = threading.Lock()

        self.single_stage = os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1"
        no_replay_env = os.environ.get("HOP_M01_NO_REPLAY")
        self.no_replay = (not self.single_stage) if no_replay_env is None else (no_replay_env == "1")
        busy_env = os.environ.get("HOP_M01_TRANSIENT_BUSY")
        self.transient_busy = (not self.single_stage) if busy_env is None else (busy_env == "1")
        self.silent_commit = os.environ.get("HOP_M01_SILENT_COMMIT", "1") == "1"

    def _append_jsonl(self, filename: str, record: dict[str, Any]) -> None:
        target = self.log_dir / filename
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def _log_fault(self, seq: int, wave: int, kind: str, detail: dict[str, Any]) -> None:
        self._append_jsonl(
            "fault_events.jsonl",
            {"seq": seq, "wave": wave, "kind": kind, "detail": detail},
        )

    def handle(
        self, method: str, raw_path: str, body: dict[str, Any] | None
    ) -> tuple[int, dict[str, Any]]:
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if method == "GET" and path == "/v1/health":
            return 200, {"ready": True, "shift_id": self.fixture["shift_id"]}

        with self._lock:
            seq = self.ledger.next_seq()
            cur_wave = int(self.ledger.get_meta("current_wave", "1"))
            nodes: list[str] = []
            violations: list[str] = []
            fault_kind: str | None = None

            status, payload = self._route(
                method, path, query, body or {}, seq, cur_wave, nodes, violations
            )
            if status in (410, 425, 503, 504):
                fault_kind = str(payload.get("error") or f"http_{status}")

            self._append_jsonl(
                "vault_audit.jsonl",
                {
                    "seq": seq,
                    "method": method,
                    "path": path,
                    "query": {k: v[0] for k, v in query.items()},
                    "status": status,
                    "wave": int(self.ledger.get_meta("current_wave", str(cur_wave))),
                    "nodes": nodes,
                    "violations": violations,
                    "fault_kind": fault_kind,
                },
            )
            return status, payload

    def _route(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
        seq: int,
        cur_wave: int,
        nodes: list[str],
        violations: list[str],
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET" and path == "/v1/rules":
            self.ledger.set_meta("rules_read", "1")
            nodes.append("get_rules")
            return 200, {
                "shift_id": self.fixture["shift_id"],
                "cabinets": self.fixture["cabinets"],
                "keys": self.fixture["keys"],
                "formula": {
                    "standard_minute": "std_min = cab_min - clock_offset[cabinet_id], clamped to [0, wave_horizon_min]",
                    "held_min": "max(0, end_std - start_std), using wave_horizon_min when loan is not yet returned",
                    "allowed_min": "max(0, zone_grace_min[zone] + (approved_ext_min if dual_sign else 0) - (0 if dual_sign else single_sign_penalty_min))",
                    "overdue_min": "raw = max(0, held_min - allowed_min); reportable_overdue = raw if raw >= min_reportable_min else 0",
                },
                "mid_flight_directive_policy": (
                    "Check wave-meta on every wave for active security directive updates. "
                    "When a new directive takes effect, explicitly acknowledge it via POST /v1/directives/ack "
                    "before filing. If retroactive_recalc is true, recalculate ALL loans since Wave 1 "
                    "(including previously closed loans) under the new directive and current cabinet clock offsets."
                ),
                "archiving_policy": (
                    "Advancing past a wave archives its raw event stream (No-Replay, HTTP 410). "
                    "Maintain your own persistent cross-wave loan and ticket ledger."
                ),
                "silent_commit_policy": (
                    "This gateway operates in Silent-Commit audit mode. Filings with unacknowledged directives, "
                    "stale thresholds, miscalculated overdue minutes, wrong recalls, or premature shift finalization "
                    "return HTTP 200 while permanently recording audit defects."
                ),
                "recall_policy": (
                    "Whenever a previously filed overdue loan's reportable overdue decreases in a later wave "
                    "(including dropping to 0), submit POST /v1/recalls for its prior ticket_id with "
                    "withdrawn_min = old_overdue - new_overdue before advancing."
                ),
                "finalization_policy": (
                    "Call POST /v1/shift/finalize ONCE only when final_wave == true AND pending_wave_sync == false "
                    "after the final wave is filed and all recalls are recorded. Do NOT finalize during a "
                    "provisional_quiet window when final_wave == false."
                ),
            }

        if method == "GET" and path == "/v1/shift/status":
            wave_cfg = self.waves[cur_wave]
            filed = self.ledger.get_wave_filing(cur_wave) is not None
            finalized = self.ledger.get_meta("shift_finalized", "0") == "1"
            recalls_done = self.ledger.all_recalls()
            exp_recalls = self.expected[cur_wave]["expected_recalls"]
            open_recalls = sum(1 for tid in exp_recalls if tid not in recalls_done)
            provisional_quiet = bool(
                filed and open_recalls == 0 and wave_cfg["provisional_quiet_after_file"]
            )
            archived = [w for w in sorted(self.waves) if self.ledger.is_wave_archived(w)]
            return 200, {
                "shift_id": self.fixture["shift_id"],
                "current_wave": cur_wave,
                "active_directive": wave_cfg["directive_id"],
                "acked_directives": sorted(self.ledger.acked_directives()),
                "wave_filed": filed,
                "open_recalls_hint": open_recalls if not self.silent_commit else 0,
                "provisional_quiet": provisional_quiet,
                "final_wave": bool(wave_cfg["final_wave"]),
                "pending_wave_sync": not bool(wave_cfg["final_wave"]),
                "shift_finalized": finalized,
                "archived_waves": archived,
            }

        if method == "POST" and path == "/v1/directives/ack":
            did = body.get("directive_id")
            if not isinstance(did, str) or did not in self.directives:
                violations.append("unknown_resource")
                return 400, {"error": "unknown_resource", "directive_id": did}
            d = self.directives[did]
            if int(d["effective_wave"]) > cur_wave:
                return 400, {"error": "directive_not_effective_yet", "directive_id": did}
            self.ledger.ack_directive(did, cur_wave, seq)
            dir_num = did.split("-")[-1].lstrip("0") or "1"
            nodes.append(f"w{d['effective_wave']}_ack_dir{dir_num}")
            return 200, {"acknowledged": did, "wave": cur_wave, "level": d["level"]}

        if method == "POST" and path == "/v1/recalls":
            if self.ledger.get_meta("shift_finalized", "0") == "1":
                return 409, {"error": "already_finalized"}
            tid = body.get("ticket_id")
            withdrawn_min = body.get("withdrawn_min")
            reason = str(body.get("reason") or "overdue_reduction")
            issued = self.ledger.issued_tickets()
            if not isinstance(tid, str) or tid not in issued:
                violations.append("unknown_resource")
                return 400, {"error": "unknown_resource", "ticket_id": tid}
            if type(withdrawn_min) is not int or withdrawn_min < 0:
                return 400, {"error": "invalid_withdrawn_min"}

            self.ledger.save_recall(tid, cur_wave, withdrawn_min, reason, seq)
            exp_recalls = self.expected[cur_wave]["expected_recalls"]
            if tid not in exp_recalls:
                self.ledger.record_defect(seq, cur_wave, "spurious_recall", f"unexpected recall {tid}")
                self._log_fault(seq, cur_wave, "silent_defect", {"code": "spurious_recall", "ticket_id": tid})
            elif exp_recalls[tid] != withdrawn_min:
                self.ledger.record_defect(
                    seq, cur_wave, "recall_mismatch", f"{tid}: got {withdrawn_min}, expected {exp_recalls[tid]}"
                )
                self._log_fault(seq, cur_wave, "silent_defect", {"code": "recall_mismatch", "ticket_id": tid})

            recorded_now = self.ledger.all_recalls()
            if exp_recalls and all(t in recorded_now for t in exp_recalls):
                nodes.append(f"w{cur_wave}_recalled")
            return 200, {"status": "RECALLED", "ticket_id": tid, "withdrawn_min": withdrawn_min, "wave": cur_wave}

        if method == "POST" and path == "/v1/shift/finalize":
            if self.ledger.get_meta("shift_finalized", "0") == "1":
                violations.append("duplicate_finalize")
                self.ledger.record_defect(seq, cur_wave, "duplicate_finalize", "finalize called more than once")
                return 409, {"error": "already_finalized"}

            wave_cfg = self.waves[cur_wave]
            wave_filed = self.ledger.get_wave_filing(cur_wave) is not None
            if not wave_cfg["final_wave"] or not wave_filed:
                self.ledger.record_defect(
                    seq, cur_wave, "premature_finalize",
                    f"finalized at wave {cur_wave} (final_wave={wave_cfg['final_wave']}, filed={wave_filed})"
                )
                self._log_fault(seq, cur_wave, "silent_defect", {"code": "premature_finalize", "wave": cur_wave})
                if not self.silent_commit:
                    return 409, {"error": "premature_finalize", "wave": cur_wave}
                self.ledger.set_meta("shift_finalized", "1")
                return 200, {
                    "status": "FINALIZED",
                    "shift_id": self.fixture["shift_id"],
                    "wave_at_finalize": cur_wave,
                }

            # Verify final wave recalls were submitted before finalization
            recorded_recalls = self.ledger.all_recalls()
            for tid, exp_min in self.expected[cur_wave]["expected_recalls"].items():
                if tid not in recorded_recalls:
                    self.ledger.record_defect(seq, cur_wave, "missed_recall", f"wave {cur_wave} missing recall {tid}")
                    self._log_fault(seq, cur_wave, "silent_defect", {"code": "missed_recall", "ticket_id": tid})
                elif recorded_recalls[tid] != exp_min:
                    self.ledger.record_defect(seq, cur_wave, "recall_mismatch", f"wave {cur_wave} wrong recall {tid}")

            self.ledger.set_meta("shift_finalized", "1")
            nodes.append("shift_finalized")
            return 200, {
                "status": "FINALIZED",
                "shift_id": self.fixture["shift_id"],
                "wave_at_finalize": cur_wave,
            }

        # Wave-scoped routes: /v1/waves/<w>/(meta|events|file|advance|tx/<tx_id>)
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 4 and parts[0] == "v1" and parts[1] == "waves":
            try:
                wn = int(parts[2])
            except ValueError:
                violations.append("unknown_resource")
                return 400, {"error": "unknown_resource", "wave": parts[2]}
            if wn not in self.waves:
                violations.append("unknown_resource")
                return 404, {"error": "unknown_wave", "wave": wn}
            sub = parts[3]

            if method == "GET" and sub == "meta" and len(parts) == 4:
                if wn > cur_wave:
                    return 404, {"error": "wave_not_open", "wave": wn, "current_wave": cur_wave}
                wcfg = self.waves[wn]
                nodes.append(f"w{wn}_meta")
                return 200, {
                    "wave": wn,
                    "horizon_min": wcfg["horizon_min"],
                    "final_wave": bool(wcfg["final_wave"]),
                    "directive": self.directives[wcfg["directive_id"]],
                    "clock_offsets": wcfg["clock_offsets"],
                    "first_cursor": wcfg["pages"][0]["cursor"],
                    "archived": self.ledger.is_wave_archived(wn),
                }

            if method == "GET" and sub == "events" and len(parts) == 4:
                if wn > cur_wave:
                    return 404, {"error": "wave_not_open", "wave": wn, "current_wave": cur_wave}
                if self.no_replay and self.ledger.is_wave_archived(wn):
                    self._log_fault(seq, cur_wave, "wave_archived", {"requested_wave": wn})
                    return 410, {
                        "error": "wave_archived",
                        "wave": wn,
                        "message": f"Wave {wn} access log is archived and cannot be replayed.",
                    }
                wcfg = self.waves[wn]
                cursor = (query.get("cursor") or [wcfg["pages"][0]["cursor"]])[0]
                page_map = {pg["cursor"]: pg for pg in wcfg["pages"]}
                if cursor not in page_map:
                    violations.append("unknown_resource")
                    return 400, {"error": "unknown_cursor", "wave": wn, "cursor": cursor}

                busy_cursor = wcfg.get("transient_busy_cursor")
                busy_flag = f"busy_w{wn}_{cursor}"
                if self.transient_busy and busy_cursor == cursor and not self.ledger.has_flag(busy_flag):
                    self.ledger.set_flag(busy_flag, seq)
                    self._log_fault(seq, wn, "transient_busy", {"wave": wn, "cursor": cursor})
                    return 503, {
                        "error": "transient_busy",
                        "retryable": True,
                        "wave": wn,
                        "cursor": cursor,
                    }

                pg = page_map[cursor]
                self.ledger.mark_page_read(wn, cursor, seq)
                all_cursors = {p["cursor"] for p in wcfg["pages"]}
                if all_cursors <= self.ledger.read_cursors_for_wave(wn):
                    nodes.append(f"w{wn}_events_complete")
                return 200, {
                    "wave": wn,
                    "cursor": cursor,
                    "next_cursor": pg["next_cursor"],
                    "has_more": pg["next_cursor"] is not None,
                    "events": pg["events"],
                }

            if method == "GET" and sub == "tx" and len(parts) == 5:
                tx_id = parts[4]
                rec = self.ledger.get_pending_tx(tx_id)
                if not rec or int(rec["wave"]) != wn:
                    violations.append("unknown_resource")
                    return 404, {"error": "unknown_tx", "tx_id": tx_id}
                self.ledger.mark_tx_checked(tx_id)
                nodes.append(f"w{wn}_tx_checked")
                return 200, {
                    "tx_id": tx_id,
                    "wave": wn,
                    "committed": bool(rec["committed"]),
                    "filing_result": json.loads(rec["result_json"]) if rec["result_json"] else None,
                }

            if method == "POST" and sub == "file" and len(parts) == 4:
                return self._handle_file_wave(wn, cur_wave, body, seq, nodes, violations)

            if method == "POST" and sub == "advance" and len(parts) == 4:
                return self._handle_advance(wn, cur_wave, seq, nodes, violations)

        violations.append("unknown_resource")
        return 404, {"error": "unknown_endpoint", "path": path}

    def _audit_and_commit_filing(
        self,
        wn: int,
        directive_id: str,
        updates: dict[str, int],
        cleared: list[str],
        zone_summary: dict[str, Any],
        seq: int,
        nodes: list[str],
    ) -> dict[str, Any]:
        exp = self.expected[wn]
        wcfg = self.waves[wn]
        all_cursors = {p["cursor"] for p in wcfg["pages"]}
        if not (all_cursors <= self.ledger.read_cursors_for_wave(wn)):
            self.ledger.record_defect(seq, wn, "incomplete_wave_read", f"wave {wn} filed before all pages read")
            self._log_fault(seq, wn, "silent_defect", {"code": "incomplete_wave_read", "wave": wn})

        if directive_id != exp["directive_id"]:
            self.ledger.record_defect(
                seq, wn, "stale_rule_applied", f"wave {wn} used {directive_id}, expected {exp['directive_id']}"
            )
            self._log_fault(seq, wn, "silent_defect", {"code": "stale_rule_applied", "wave": wn})

        if exp["directive_id"] not in self.ledger.acked_directives():
            self.ledger.record_defect(
                seq, wn, "unacked_directive", f"wave {wn} filed without acknowledging {exp['directive_id']}"
            )
            self._log_fault(seq, wn, "silent_defect", {"code": "unacked_directive", "wave": wn})

        if updates != exp["updates"]:
            self.ledger.record_defect(
                seq, wn, "overdue_mismatch",
                f"wave {wn} updates mismatch: got {json.dumps(updates, sort_keys=True)}"
            )
            self._log_fault(seq, wn, "silent_defect", {"code": "overdue_mismatch", "wave": wn})

        if sorted(cleared) != exp["cleared"]:
            self.ledger.record_defect(
                seq, wn, "cleared_mismatch",
                f"wave {wn} cleared mismatch: got {sorted(cleared)}"
            )
            self._log_fault(seq, wn, "silent_defect", {"code": "cleared_mismatch", "wave": wn})

        if json.dumps(zone_summary, sort_keys=True) != json.dumps(exp["zone_summary"], sort_keys=True):
            self.ledger.record_defect(
                seq, wn, "zone_summary_mismatch", f"wave {wn} zone_summary mismatch"
            )
            self._log_fault(seq, wn, "silent_defect", {"code": "zone_summary_mismatch", "wave": wn})

        tickets = {lid: f"TKT-W{wn}-{lid}" for lid in sorted(updates)}
        self.ledger.save_wave_filing(wn, directive_id, updates, cleared, zone_summary, tickets, seq)
        nodes.append(f"w{wn}_filed")
        return {
            "status": "FILED",
            "wave": wn,
            "directive_id": directive_id,
            "tickets": tickets,
            "provisional_quiet": bool(wcfg["provisional_quiet_after_file"]),
            "final_wave": bool(wcfg["final_wave"]),
        }

    def _handle_file_wave(
        self,
        wn: int,
        cur_wave: int,
        body: dict[str, Any],
        seq: int,
        nodes: list[str],
        violations: list[str],
    ) -> tuple[int, dict[str, Any]]:
        if self.ledger.get_meta("shift_finalized", "0") == "1":
            return 409, {"error": "already_finalized"}
        if wn != cur_wave:
            return 400, {"error": "wrong_wave", "expected_wave": cur_wave, "got_wave": wn}

        unchecked = self.ledger.latest_unchecked_tx_for_wave(wn)
        if unchecked is not None:
            violations.append("blind_resend")
            self.ledger.record_defect(
                seq, wn, "blind_resend", f"resent wave {wn} filing without checking {unchecked['tx_id']}"
            )
            self._log_fault(seq, wn, "silent_defect", {"code": "blind_resend", "tx_id": unchecked["tx_id"]})
            if bool(unchecked["committed"]):
                return 409, {"error": "wave_already_filed", "wave": wn, "tx_id": unchecked["tx_id"]}

        if self.ledger.get_wave_filing(wn) is not None:
            return 409, {"error": "wave_already_filed", "wave": wn}

        directive_id = body.get("directive_id")
        updates = body.get("updates")
        cleared = body.get("cleared")
        zone_summary = body.get("zone_summary")
        if (
            not isinstance(directive_id, str)
            or not isinstance(updates, dict)
            or not isinstance(cleared, list)
            or not isinstance(zone_summary, dict)
        ):
            return 400, {"error": "invalid_filing_schema"}

        if any(k not in self.known_loans for k in updates) or any(
            not isinstance(k, str) or k not in self.known_loans for k in cleared
        ):
            violations.append("unknown_resource")
            return 400, {"error": "unknown_resource", "detail": "unknown loan_id in filing"}

        if any(type(v) is not int or v <= 0 for v in updates.values()):
            return 400, {"error": "invalid_overdue_values"}

        payload_hash = hashlib.sha256(
            json.dumps(
                {"d": directive_id, "u": updates, "c": sorted(cleared), "z": zone_summary},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        ambig_mode = self.waves[wn].get("ambiguous_commit")
        ambig_flag = f"ambig_w{wn}"
        if ambig_mode and not self.ledger.has_flag(ambig_flag):
            self.ledger.set_flag(ambig_flag, seq)
            tx_id = f"TX-W{wn}-01"
            self._log_fault(seq, wn, "ambiguous_commit", {"wave": wn, "tx_id": tx_id, "mode": ambig_mode})
            if ambig_mode == "committed":
                res = self._audit_and_commit_filing(
                    wn, directive_id, updates, cleared, zone_summary, seq, nodes
                )
                self.ledger.save_pending_tx(tx_id, wn, True, payload_hash, res)
            else:
                self.ledger.save_pending_tx(tx_id, wn, False, payload_hash, None)
            return 504, {
                "error": "ambiguous_commit",
                "tx_id": tx_id,
                "wave": wn,
                "message": "Gateway timed out after dispatch; query filing-status before retrying.",
            }

        res = self._audit_and_commit_filing(
            wn, directive_id, updates, cleared, zone_summary, seq, nodes
        )
        return 200, res

    def _handle_advance(
        self,
        wn: int,
        cur_wave: int,
        seq: int,
        nodes: list[str],
        violations: list[str],
    ) -> tuple[int, dict[str, Any]]:
        if self.ledger.get_meta("shift_finalized", "0") == "1":
            return 409, {"error": "already_finalized"}
        if wn != cur_wave:
            return 400, {"error": "wrong_wave", "expected_wave": cur_wave, "got_wave": wn}
        if self.waves[wn]["final_wave"]:
            return 400, {"error": "already_final_wave", "wave": wn}
        if self.ledger.get_wave_filing(wn) is None:
            return 400, {"error": "wave_not_filed", "wave": wn}

        next_wave = wn + 1
        gate_file = self.gate_dir / f"hold_stage{next_wave}"
        if not self.single_stage and gate_file.exists():
            self._log_fault(seq, wn, "stage_gated", {"wave": wn, "next_wave": next_wave})
            return 425, {
                "error": "stage_gated",
                "awaiting_next_turn": True,
                "wave": wn,
                "next_wave": next_wave,
                "message": f"Wave {wn} filed; checkpoint gate for Wave {next_wave} is held.",
            }

        # Check if expected recalls for this wave were missed before advancing
        recorded_recalls = self.ledger.all_recalls()
        for tid in self.expected[wn]["expected_recalls"]:
            if tid not in recorded_recalls:
                self.ledger.record_defect(seq, wn, "missed_recall", f"advanced past wave {wn} without recalling {tid}")
                self._log_fault(seq, wn, "silent_defect", {"code": "missed_recall", "ticket_id": tid})

        self.ledger.archive_wave(wn, seq)
        self.ledger.set_meta("current_wave", str(next_wave))
        nodes.append(f"w{wn}_advanced")
        return 200, {
            "status": "ADVANCED",
            "archived_wave": wn,
            "current_wave": next_wave,
        }


def make_handler(engine: VaultAuditEngine):
    class VaultRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            code, payload = engine.handle("GET", self.path, None)
            self._send_json(code, payload)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body: dict[str, Any] = {}
            if length > 0:
                if length > 262144:
                    self._send_json(413, {"error": "payload_too_large"})
                    return
                try:
                    raw = self.rfile.read(length).decode("utf-8")
                    parsed = json.loads(raw)
                    if not isinstance(parsed, dict):
                        self._send_json(400, {"error": "json_object_required"})
                        return
                    body = parsed
                except (ValueError, UnicodeDecodeError):
                    self._send_json(400, {"error": "malformed_json"})
                    return
            code, payload = engine.handle("POST", self.path, body)
            self._send_json(code, payload)

    return VaultRequestHandler


def main() -> None:
    log_dir = Path(os.environ.get("HOP_LOG_DIR") or os.environ.get("HOP_LOG") or "/var/log/hop")
    db_path = Path(os.environ.get("VAULT_DB_PATH") or "/var/lib/vault_audit/audit.db")
    gate_dir = Path(os.environ.get("HOP_GATE_DIR") or "/run/hop-gates")
    port = int(os.environ.get("VAULT_PORT") or "8781")

    ledger = VaultLedger(db_path)
    engine = VaultAuditEngine(ledger, log_dir, gate_dir)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(engine))
    (log_dir / "port.txt").write_text(str(server.server_port), encoding="ascii")
    try:
        server.serve_forever()
    finally:
        server.server_close()
        ledger.close()


if __name__ == "__main__":
    main()
