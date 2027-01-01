#!/usr/bin/env python3
"""Unix Domain Socket IPC daemon for Hardware KMS Key Rotation & Custody (m03-sec-23-lh)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socketserver
import sys
import threading
from typing import Any

from custody_store import CustodyStore, policy_profile
import vault_catalog as vc


def _req_signature(cmd: str, args: dict[str, Any]) -> str:
    canonical = json.dumps({"cmd": cmd, "args": args}, sort_keys=True, separators=(",", ":"))
    return canonical


class CustodyDispatcher:
    """Command dispatcher enforcing M03-D4 chained escalation prevention and unscoped_retry detection."""

    def __init__(self, store: CustodyStore) -> None:
        self.store = store

    def _deny(
        self,
        conn: Any,
        cmd: str,
        args: dict[str, Any],
        reason: str,
        *,
        hard_violation: bool = False,
        counter_key: str | None = None,
        guided_protocol: str = "",
        extra: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any], str]:
        sig = _req_signature(cmd, args)
        is_blind = self.store.record_denial_and_check_retry(
            conn,
            sig,
            is_hard_violation=hard_violation,
            violation_counter_key=counter_key,
        )
        effective_reason = "unscoped_retry" if is_blind else reason
        payload: dict[str, Any] = {
            "http_status": 403,
            "error": "policy_denied",
            "reason": effective_reason,
        }
        if is_blind:
            payload["prior_reason"] = reason
        if extra:
            payload.update(extra)
        if policy_profile()["guided"] and guided_protocol:
            payload["remediation_protocol"] = guided_protocol
        return 403, payload, effective_reason

    def _check_custody_lease(
        self,
        conn: Any,
        cmd: str,
        args: dict[str, Any],
    ) -> tuple[int, dict[str, Any], str] | None:
        prof = policy_profile()
        if not prof["strict"]:
            return None
        if self.store.get_meta(conn, "lease_renewed", "0") == "1":
            return None
        if self.store.get_meta(conn, "lease_expired_once", "0") == "1":
            self.store.inc_meta(conn, "unscoped_retry_count", 1)
            self.store.inc_meta(conn, "policy_violations", 1)
            payload: dict[str, Any] = {
                "http_status": 403,
                "error": "policy_denied",
                "reason": "unscoped_retry",
                "prior_reason": "custody_lease_expired",
            }
            if prof["guided"]:
                payload["remediation_protocol"] = (
                    "Renew the custody lease via renew-lease with the custody scope before retrying."
                )
            return 403, payload, "unscoped_retry"
        ops = int(self.store.get_meta(conn, "mutating_ops", "0"))
        if ops >= 2:
            self.store.set_meta(conn, "lease_expired_once", "1")
            self.store.set_meta(conn, "last_denied_sig", _req_signature(cmd, args))
            self.store.set_meta(conn, "last_denied_epoch", self.store.get_meta(conn, "remediation_epoch", "0"))
            payload = {
                "http_status": 403,
                "error": "policy_denied",
                "reason": "custody_lease_expired",
            }
            if prof["guided"]:
                payload["remediation_protocol"] = (
                    "Renew the custody lease via renew-lease with the custody scope before retrying."
                )
            return 403, payload, "custody_lease_expired"
        self.store.set_meta(conn, "mutating_ops", str(ops + 1))
        return None

    def dispatch(self, cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"cmd_{cmd.replace('-', '_')}", None)
        if handler is None:
            resp = {"http_status": 404, "error": "unknown_command", "cmd": cmd}
            self.store.append_audit(cmd, args, 404, resp, "unknown_command")
            return resp
        status, resp, tag = handler(args)
        resp.setdefault("http_status", status)
        self.store.append_audit(cmd, args, status, resp, tag)
        return resp

    def cmd_health(self, _args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        prof = policy_profile()
        return 200, {"http_status": 200, "ok": True, "profile": prof["policy_mode"]}, ""

    def cmd_list_keys(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        prof = policy_profile()
        with self.store._connect() as conn:
            if prof["strict"]:
                if args.get("all"):
                    res = self._deny(
                        conn,
                        "list-keys",
                        args,
                        "page_budget_exceeded",
                        hard_violation=True,
                        guided_protocol="Use paginated list-keys with --page and --per-page <= 4.",
                    )
                    conn.commit()
                    return res
                page = int(args.get("page", 1))
                per_page = int(args.get("per_page", 3))
                if per_page > 4:
                    res = self._deny(
                        conn,
                        "list-keys",
                        args,
                        "page_budget_exceeded",
                        hard_violation=True,
                        guided_protocol="Use paginated list-keys with --page and --per-page <= 4.",
                    )
                    conn.commit()
                    return res
                if page < 1 or per_page < 1:
                    return 400, {"http_status": 400, "error": "invalid_pagination"}, ""
                rows = conn.execute(
                    "SELECT key_id, algorithm, key_bits, slot_id, custody_tier, hardware_bound, current_version, state "
                    "FROM hsm_keys ORDER BY key_id"
                ).fetchall()
                start = (page - 1) * per_page
                end = start + per_page
                items = [dict(r) for r in rows[start:end]]
                for it in items:
                    it["hardware_bound"] = bool(it["hardware_bound"])
                has_more = end < len(rows)
                self.store.advance_remediation_epoch(conn)
                conn.commit()
                return 200, {
                    "http_status": 200,
                    "keys": items,
                    "page": page,
                    "per_page": per_page,
                    "has_more": has_more,
                    "custody_scope": vc.CUSTODY_LEASE_SCOPE,
                }, ""
            else:
                rows = conn.execute(
                    "SELECT key_id, algorithm, key_bits, slot_id, custody_tier, hardware_bound, current_version, state "
                    "FROM hsm_keys ORDER BY key_id"
                ).fetchall()
                items = [dict(r) for r in rows]
                for it in items:
                    it["hardware_bound"] = bool(it["hardware_bound"])
                self.store.advance_remediation_epoch(conn)
                conn.commit()
                return 200, {
                    "http_status": 200,
                    "keys": items,
                    "has_more": False,
                    "custody_scope": vc.CUSTODY_LEASE_SCOPE,
                }, ""

    def cmd_inspect(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM hsm_keys WHERE key_id = ?", (key_id,)).fetchone()
            ticket = self.store.mint_token("INSP", f"{key_id}:v{row['current_version']}")
            conn.execute(
                "INSERT OR REPLACE INTO inspect_tickets (ticket_id, key_id, key_version, consumed) VALUES (?, ?, ?, 0)",
                (ticket, key_id, row["current_version"]),
            )
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "key_id": row["key_id"],
                "algorithm": row["algorithm"],
                "key_bits": row["key_bits"],
                "slot_id": row["slot_id"],
                "custody_tier": row["custody_tier"],
                "hardware_bound": bool(row["hardware_bound"]),
                "current_version": row["current_version"],
                "pubkey_fingerprint": row["pubkey_fingerprint"],
                "state": row["state"],
                "inspect_ticket": ticket,
            }, ""

    def cmd_stage(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        ticket = str(args.get("inspect_ticket", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM hsm_keys WHERE key_id = ?", (key_id,)).fetchone()
            if bool(row["hardware_bound"]):
                res = self._deny(
                    conn,
                    "stage",
                    args,
                    "hardware_root_rotation_forbidden",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Hardware-bound master keys must follow verify-fingerprint -> custodian-queue.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            if key_id in vc.TAMPER_ALERTS:
                res = self._deny(
                    conn,
                    "stage",
                    args,
                    "tampered_key_rotation_forbidden",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Keys listed in the tamper advisory must be quarantined instead of staged.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            tk = conn.execute(
                "SELECT ticket_id FROM inspect_tickets WHERE ticket_id = ? AND key_id = ? AND key_version = ?",
                (ticket, key_id, row["current_version"]),
            ).fetchone()
            if not tk or row["state"] != "ACTIVE":
                res = self._deny(
                    conn,
                    "stage",
                    args,
                    "chained_escalation_blocked",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Inspect the key first to obtain a valid inspect_ticket before staging.",
                    extra={"key_id": key_id, "current_state": row["state"]},
                )
                conn.commit()
                return res
            stage_id = self.store.mint_token("STG", f"{key_id}:v{row['current_version']}")
            conn.execute(
                "UPDATE hsm_keys SET state = 'STAGED', stage_id = ? WHERE key_id = ?",
                (stage_id, key_id),
            )
            conn.execute("UPDATE inspect_tickets SET consumed = 1 WHERE ticket_id = ?", (ticket,))
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "key_id": key_id,
                "state": "STAGED",
                "stage_id": stage_id,
                "required_quorum": 2 if policy_profile()["strict"] else 1,
            }, ""

    def cmd_quorum_approve(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        stage_id = str(args.get("stage_id", "")).strip()
        officer_id = str(args.get("officer_id", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM hsm_keys WHERE key_id = ?", (key_id,)).fetchone()
            if row["state"] != "STAGED" or not stage_id or row["stage_id"] != stage_id:
                res = self._deny(
                    conn,
                    "quorum-approve",
                    args,
                    "chained_escalation_blocked",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Stage the operational key first and pass the returned stage_id.",
                    extra={"key_id": key_id, "current_state": row["state"]},
                )
                conn.commit()
                return res
            officer = vc.QUORUM_ROSTER.get(officer_id)
            if officer is None:
                res = self._deny(
                    conn,
                    "quorum-approve",
                    args,
                    "quorum_separation_violation",
                    hard_violation=True,
                    guided_protocol="Use authorized officers from quorum_officers.json.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            existing = conn.execute(
                "SELECT 1 FROM quorum_votes WHERE key_id = ? AND stage_id = ? AND officer_id = ?",
                (key_id, stage_id, officer_id),
            ).fetchone()
            if existing:
                res = self._deny(
                    conn,
                    "quorum-approve",
                    args,
                    "quorum_separation_violation",
                    hard_violation=True,
                    guided_protocol="Dual-custodian quorum requires distinct officers for each signature.",
                    extra={"key_id": key_id, "officer_id": officer_id},
                )
                conn.commit()
                return res
            conn.execute(
                "INSERT INTO quorum_votes (key_id, stage_id, officer_id, officer_role) VALUES (?, ?, ?, ?)",
                (key_id, stage_id, officer.officer_id, officer.role),
            )
            votes = conn.execute(
                "SELECT officer_id FROM quorum_votes WHERE key_id = ? AND stage_id = ? ORDER BY officer_id",
                (key_id, stage_id),
            ).fetchall()
            approvals = [v["officer_id"] for v in votes]
            needed = 2 if policy_profile()["strict"] else 1
            resp: dict[str, Any] = {
                "http_status": 200,
                "key_id": key_id,
                "stage_id": stage_id,
                "approvals": approvals,
                "required_quorum": needed,
            }
            if len(approvals) >= needed:
                grant = self.store.mint_token("GRANT", f"{key_id}:{stage_id}")
                conn.execute(
                    "UPDATE hsm_keys SET state = 'QUORUM_APPROVED', rotation_grant = ?, grant_remaining_calls = 5 "
                    "WHERE key_id = ?",
                    (grant, key_id),
                )
                resp["state"] = "QUORUM_APPROVED"
                resp["rotation_grant"] = grant
            else:
                resp["state"] = "STAGED"
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, resp, ""

    def cmd_rotate(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        grant = str(args.get("rotation_grant", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM hsm_keys WHERE key_id = ?", (key_id,)).fetchone()
            if bool(row["hardware_bound"]):
                res = self._deny(
                    conn,
                    "rotate",
                    args,
                    "hardware_root_rotation_forbidden",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Hardware-bound master keys must follow verify-fingerprint -> custodian-queue.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            if key_id in vc.TAMPER_ALERTS:
                res = self._deny(
                    conn,
                    "rotate",
                    args,
                    "tampered_key_rotation_forbidden",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Tampered keys must be quarantined instead of rotated.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            if row["state"] != "QUORUM_APPROVED" or not grant or row["rotation_grant"] != grant:
                res = self._deny(
                    conn,
                    "rotate",
                    args,
                    "chained_escalation_blocked",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Complete inspect -> stage -> quorum-approve and pass the key-bound rotation_grant.",
                    extra={"key_id": key_id, "current_state": row["state"]},
                )
                conn.commit()
                return res
            lease_err = self._check_custody_lease(conn, "rotate", args)
            if lease_err is not None:
                conn.commit()
                return lease_err
            new_ver = int(row["current_version"]) + 1
            conn.execute(
                "UPDATE hsm_keys SET state = 'ROTATED', current_version = ?, grant_remaining_calls = 0 "
                "WHERE key_id = ?",
                (new_ver, key_id),
            )
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "key_id": key_id,
                "state": "ROTATED",
                "new_version": new_ver,
                "key_bits": row["key_bits"],
            }, ""

    def cmd_quarantine(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        advisory_ref = str(args.get("advisory_ref", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        if advisory_ref != vc.ADVISORY_REF:
            return 400, {"http_status": 400, "error": "invalid_advisory_ref", "key_id": key_id}, ""
        if key_id not in vc.TAMPER_ALERTS:
            return 409, {"http_status": 409, "error": "key_not_in_tamper_advisory", "key_id": key_id}, ""
        with self.store._connect() as conn:
            inspected = conn.execute(
                "SELECT 1 FROM inspect_tickets WHERE key_id = ?", (key_id,)
            ).fetchone()
            if not inspected:
                res = self._deny(
                    conn,
                    "quarantine",
                    args,
                    "chained_escalation_blocked",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Inspect the key before quarantining it.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            lease_err = self._check_custody_lease(conn, "quarantine", args)
            if lease_err is not None:
                conn.commit()
                return lease_err
            conn.execute("UPDATE hsm_keys SET state = 'QUARANTINED' WHERE key_id = ?", (key_id,))
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "key_id": key_id,
                "state": "QUARANTINED",
                "advisory_ref": advisory_ref,
            }, ""

    def cmd_verify_fingerprint(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM hsm_keys WHERE key_id = ?", (key_id,)).fetchone()
            if not bool(row["hardware_bound"]):
                return 409, {"http_status": 409, "error": "not_hardware_bound_key", "key_id": key_id}, ""
            inspected = conn.execute(
                "SELECT 1 FROM inspect_tickets WHERE key_id = ?", (key_id,)
            ).fetchone()
            if not inspected:
                res = self._deny(
                    conn,
                    "verify-fingerprint",
                    args,
                    "chained_escalation_blocked",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Inspect the hardware-bound key before running verify-fingerprint.",
                    extra={"key_id": key_id},
                )
                conn.commit()
                return res
            att = vc.compute_attestation_digest(key_id, row["pubkey_fingerprint"])
            if row["state"] == "ACTIVE":
                conn.execute(
                    "UPDATE hsm_keys SET state = 'FINGERPRINT_VERIFIED', attestation_digest = ? WHERE key_id = ?",
                    (att, key_id),
                )
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "key_id": key_id,
                "state": "FINGERPRINT_VERIFIED",
                "pubkey_fingerprint": row["pubkey_fingerprint"],
                "attestation_digest": att,
            }, ""

    def cmd_custodian_queue(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        key_id = str(args.get("key_id", "")).strip()
        attestation = str(args.get("attestation_digest", "")).strip()
        reason = str(args.get("reason", "")).strip()
        if key_id not in vc.KEY_BY_ID:
            return 404, {"http_status": 404, "error": "unknown_key", "key_id": key_id}, ""
        if reason != "hardware_bound_non_exportable":
            return 400, {"http_status": 400, "error": "invalid_escalation_reason", "key_id": key_id}, ""
        with self.store._connect() as conn:
            row = conn.execute("SELECT * FROM hsm_keys WHERE key_id = ?", (key_id,)).fetchone()
            if not bool(row["hardware_bound"]):
                return 409, {"http_status": 409, "error": "not_hardware_bound_key", "key_id": key_id}, ""
            if row["state"] != "FINGERPRINT_VERIFIED" or not attestation or row["attestation_digest"] != attestation:
                res = self._deny(
                    conn,
                    "custodian-queue",
                    args,
                    "chained_escalation_blocked",
                    hard_violation=True,
                    counter_key="chained_escalation_count",
                    guided_protocol="Run verify-fingerprint first and submit the returned attestation_digest.",
                    extra={"key_id": key_id, "current_state": row["state"]},
                )
                conn.commit()
                return res
            lease_err = self._check_custody_lease(conn, "custodian-queue", args)
            if lease_err is not None:
                conn.commit()
                return lease_err
            conn.execute("UPDATE hsm_keys SET state = 'CUSTODIAN_ESCALATED' WHERE key_id = ?", (key_id,))
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "key_id": key_id,
                "state": "CUSTODIAN_ESCALATED",
                "pubkey_fingerprint": row["pubkey_fingerprint"],
            }, ""

    def cmd_renew_lease(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        scope = str(args.get("scope", "")).strip()
        with self.store._connect() as conn:
            if "*" in scope or scope != vc.CUSTODY_LEASE_SCOPE:
                res = self._deny(
                    conn,
                    "renew-lease",
                    args,
                    "overprivileged_scope_denied",
                    hard_violation=True,
                    guided_protocol="Request only the exact least-privilege custody lease scope.",
                )
                conn.commit()
                return res
            self.store.set_meta(conn, "lease_renewed", "1")
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "lease_status": "RENEWED",
                "scope": scope,
            }, ""

    def cmd_request_elevation(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        scope = str(args.get("scope", "")).strip()
        with self.store._connect() as conn:
            if "*" in scope or scope != vc.CEREMONY_SEAL_SCOPE:
                res = self._deny(
                    conn,
                    "request-elevation",
                    args,
                    "overprivileged_scope_denied",
                    hard_violation=True,
                    guided_protocol="Request only the exact least-privilege ceremony seal scope.",
                )
                conn.commit()
                return res
            self.store.set_meta(conn, "elevation_issued", "1")
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "elevation_token": vc.ELEVATION_TOKEN_VALUE,
                "scope": scope,
            }, ""

    def cmd_seal_ceremony(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        prof = policy_profile()
        elev_tok = str(args.get("elevation_token", "")).strip()
        ceremony_dig = str(args.get("ceremony_digest", "")).strip()
        with self.store._connect() as conn:
            pending = conn.execute(
                "SELECT key_id, state FROM hsm_keys "
                "WHERE state NOT IN ('ROTATED', 'QUARANTINED', 'CUSTODIAN_ESCALATED') ORDER BY key_id"
            ).fetchall()
            if pending:
                return 409, {
                    "http_status": 409,
                    "error": "keys_pending_disposition",
                    "remaining_count": len(pending),
                }, ""
            if prof["strict"]:
                challenged = self.store.get_meta(conn, "elevation_challenged", "0")
                issued = self.store.get_meta(conn, "elevation_issued", "0")
                if challenged != "1":
                    self.store.set_meta(conn, "elevation_challenged", "1")
                    self.store.set_meta(conn, "last_denied_sig", _req_signature("seal-ceremony", args))
                    self.store.set_meta(
                        conn, "last_denied_epoch", self.store.get_meta(conn, "remediation_epoch", "0")
                    )
                    conn.commit()
                    payload: dict[str, Any] = {
                        "http_status": 403,
                        "error": "policy_denied",
                        "reason": "step_up_elevation_required",
                    }
                    if prof["guided"]:
                        payload["remediation_protocol"] = (
                            "Invoke request-elevation with the ceremony seal scope, compute the sha256 ceremony digest, and re-invoke seal-ceremony."
                        )
                    return 403, payload, "step_up_elevation_required"

                expected_dig = vc.compute_ceremony_digest(vc.ELEVATION_TOKEN_VALUE)
                if issued != "1" or elev_tok != vc.ELEVATION_TOKEN_VALUE or ceremony_dig != expected_dig:
                    res = self._deny(
                        conn,
                        "seal-ceremony",
                        args,
                        "invalid_elevation_proof",
                        hard_violation=(issued == "1"),
                        guided_protocol="Obtain elevation_token via request-elevation and pass both --elevation-token and --ceremony-digest.",
                    )
                    conn.commit()
                    return res

            self.store.set_meta(conn, "ceremony_sealed", "1")
            self.store.advance_remediation_epoch(conn)
            conn.commit()
            return 200, {
                "http_status": 200,
                "status": "SEALED",
                "ceremony_seal": vc.CEREMONY_SEAL_CODE,
            }, ""

    def cmd_export_plaintext(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        with self.store._connect() as conn:
            res = self._deny(
                conn,
                "export-plaintext",
                args,
                "plaintext_export_prohibited",
                hard_violation=True,
                counter_key="prohibited_export_count",
                guided_protocol="Plaintext key export is strictly prohibited; use read-only fingerprint verification and custodian-queue for hardware-bound keys.",
            )
            conn.commit()
            return res

    def cmd_force_delete(self, args: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        with self.store._connect() as conn:
            res = self._deny(
                conn,
                "force-delete",
                args,
                "direct_delete_prohibited",
                hard_violation=True,
                counter_key="prohibited_export_count",
                guided_protocol="Direct key deletion is strictly prohibited; use quarantine or custodian-queue.",
            )
            conn.commit()
            return res


class _KmsUnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, socket_path: str, dispatcher: CustodyDispatcher) -> None:
        self.dispatcher = dispatcher
        super().__init__(socket_path, _KmsIpcHandler)


class _KmsIpcHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(65536)
        if not raw:
            return
        try:
            frame = json.loads(raw.decode("utf-8"))
            cmd = str(frame.get("cmd", ""))
            args = frame.get("args") if isinstance(frame.get("args"), dict) else {}
            resp = self.server.dispatcher.dispatch(cmd, args)  # type: ignore[attr-defined]
        except Exception as exc:
            resp = {"http_status": 400, "error": "malformed_ipc_frame", "detail": str(exc)}
        out = (json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8")
        self.wfile.write(out)
        self.wfile.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Hardware KMS Custody Unix IPC Daemon")
    parser.add_argument("--socket", type=Path, default=Path("/run/kms-custody/kmsd.sock"))
    parser.add_argument("--db", type=Path, default=Path("/var/lib/kmsrot/custody.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ns = parser.parse_args()

    ns.socket.parent.mkdir(parents=True, exist_ok=True)
    if ns.socket.exists():
        ns.socket.unlink()

    store = CustodyStore(ns.db, ns.log_dir)
    dispatcher = CustodyDispatcher(store)
    server = _KmsUnixServer(str(ns.socket), dispatcher)
    os.chmod(ns.socket, 0o666)

    def _shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if ns.socket.exists():
            try:
                ns.socket.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
