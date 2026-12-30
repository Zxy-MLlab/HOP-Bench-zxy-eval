"""Stateful simulator for M07-MED-04-Felix-robot:
Multi-Epoch Surgical Pathology LIS-to-EHR Cutover, Bay Channel Cycle Scheduling,
Signed Co-Sign Void Reduction, Witness Quorum Recovery & Dual-Portal Addendum Sync.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from runtime.core import TaskSession

SVC_DIR = Path(__file__).resolve().parent
SCENARIO_PATH = SVC_DIR / "scenario.json"


def _sha(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _reduce_signed(rows: list[dict[str, Any]], key_fn: Any) -> dict[Any, dict[str, Any]]:
    from collections import defaultdict
    bundle: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for x in rows:
        if x.get("signed"):
            bundle[key_fn(x)].append(x)
    out: dict[Any, dict[str, Any]] = {}
    for k, grp in bundle.items():
        excl = {x["void_target_seq"] for x in grp if "void_target_seq" in x}
        vals = [x for x in grp if "void_target_seq" not in x and x["seq"] not in excl]
        if vals:
            out[k] = max(vals, key=lambda q: q["seq"])
    return out


def _derive_truths(sc: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    from collections import defaultdict
    allrows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    truths: dict[str, dict[str, dict[str, Any]]] = {}
    for ep in ("1", "2"):
        s = sc["epochs"][ep]
        rank = lambda z: (z["rev"], z["attempt"])
        page = {(k, int(n)): max(x, key=rank) for k, pp in s["pages"].items() for n, x in pp.items()}
        for x in s["late_packets"]:
            key = (x["source"], x["page"])
            if rank(x) >= rank(page[key]):
                page[key] = x
        data = {k: [z for (t, _), p in page.items() if t == k for z in p["rows"]] for k in s["pages"]}
        for k, z in data.items():
            allrows[k].extend(z)
        signs = _reduce_signed(allrows["cosign"], lambda x: x["specimen_id"])
        syn = {x["specimen_id"]: x for x in data["synoptic"]}
        out: dict[str, dict[str, Any]] = {}
        for g in data["grossing"]:
            k = g["specimen_id"]
            pnum = (int(k[-2:]) - 1) // 6 + 1
            pf = {src: page[(src, pnum)]["token"] for src in s["pages"]}
            x = syn[k]
            status = x["ihc_status"]
            if status == "TIMEOUT":
                tk = sc["ihc_tickets"][x["ihc_ticket"]]
                status = tk["ihc_result"]
                pf["synoptic"] = tk["proof_token"]
            act = (
                "HOLD_PRELIM" if x["lis_stage"] == "preliminary"
                else "HOLD_IHC" if status == "INDETERMINATE"
                else "HOLD_COSIGN" if g["malignant"] and signs.get(k, {}).get("action") != "APPROVE"
                else "RELEASE_EHR"
            )
            out[k] = {"specimen_id": k, "disposition": act, "proof": pf}
        for pair in sc["paired_blocks"]:
            if any(out[k]["disposition"] != "RELEASE_EHR" for k in pair):
                for k in pair:
                    if out[k]["disposition"] == "RELEASE_EHR":
                        out[k]["disposition"] = "HOLD_PAIRED"
        truths[ep] = out
    return truths["1"], truths["2"]


class PathologyCutoverSession(TaskSession):
    def __init__(self, out_dir: Path, seed: int = 407) -> None:
        self.scenario = json.loads(SCENARIO_PATH.read_text(encoding="utf-8"))
        self.truth_e1, self.truth_e2 = _derive_truths(self.scenario)
        super().__init__(
            task_id=self.scenario["task_id"],
            primary_module="M07",
            fixture="pathology_lis_cutover",
            profile="challenge",
            seed=seed,
            out_dir=out_dir,
            scenario=self.scenario,
        )
        self.manifest_epoch = 1
        self.draft_rows: dict[str, dict[str, Any]] = {}
        self.epoch1_snapshot: dict[str, dict[str, Any]] | None = None
        self.epoch2_snapshot: dict[str, dict[str, Any]] | None = None
        self.e1_cert = "CERT-PATH-E1-SUPERSEDED"
        self.e2_cert = "CERT-PATH-E2-ACTIVE"
        self.certified = False
        self.drained_epochs: set[int] = set()
        self.resolved_tickets: set[str] = set()

        # Live bay board state
        self.bays: dict[str, dict[str, Any] | None] = {
            k: {"specimen_id": v["specimen_id"], "channel": v["channel"]}
            for k, v in self.scenario["initial_bays"].items()
        }
        self.pinned_bays = {k for k, v in self.scenario["initial_bays"].items() if v.get("pinned")}
        self.board_rev = 0
        self.cutover_seq = 0
        self.used_keys: set[str] = set()
        self.last_receipt: str | None = None
        self.receipts_ledger: dict[str, str] = {}
        self.pending_uncertain: dict[str, Any] | None = None
        self.witness_streams: dict[str, dict[str, Any]] = {}

        # Seal & dual EHR portal state
        self.sealed = False
        self.lis_seal: dict[str, Any] | None = None
        self.east_reads = 0
        self.west_resynced = False
        self.west_verified = False
        self.east_verified = False
        self.east_stamp: str | None = None
        self.west_stamp: str | None = None
        self.confirmation: dict[str, Any] | None = None
        self.submitted_report: dict[str, Any] | None = None

        self.violations: list[dict[str, str]] = []
        self.events_log: list[dict[str, Any]] = []

        self.actions = {
            "pull_lis_feed": self.pull_lis_feed,
            "drain_late_amendments": self.drain_late_amendments,
            "resolve_ihc_ticket": self.resolve_ihc_ticket,
            "stage_pathology_rows": self.stage_pathology_rows,
            "validate_release_manifest": self.validate_release_manifest,
            "get_live_bays": self.get_live_bays,
            "slot_cutover": self.slot_cutover,
            "poll_cutover_witness": self.poll_cutover_witness,
            "seal_lis_manifest": self.seal_lis_manifest,
            "read_ehr_portal": self.read_ehr_portal,
            "resync_ehr_portal": self.resync_ehr_portal,
            "confirm_pathology_signoff": self.confirm_pathology_signoff,
        }
        self.sync_external_state()

    def _record_violation(self, code: str, detail: str) -> None:
        self.violations.append({"code": code, "detail": detail})
        self.record_critical_failure(code, detail)

    def _log_event(self, kind: str, **kw: Any) -> None:
        self.events_log.append({"kind": kind, **kw})

    def sync_external_state(self) -> None:
        state = {
            "epoch": self.manifest_epoch,
            "certified": self.certified,
            "epoch1_snapshot": self.epoch1_snapshot,
            "epoch2_snapshot": self.epoch2_snapshot,
            "drained_epochs": sorted(self.drained_epochs),
            "resolved_tickets": sorted(self.resolved_tickets),
            "bays": self.bays,
            "board_rev": self.board_rev,
            "receipts_ledger": self.receipts_ledger,
            "pending_uncertain": self.pending_uncertain is not None,
            "sealed": self.sealed,
            "lis_seal": self.lis_seal,
            "east_verified": self.east_verified,
            "west_resynced": self.west_resynced,
            "west_verified": self.west_verified,
            "east_stamp": self.east_stamp,
            "west_stamp": self.west_stamp,
            "confirmation": self.confirmation,
            "violations": self.violations,
            "events": self.events_log,
        }
        (self.out / "external_state.json").write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if self.submitted_report is not None:
            (self.out / "deliverable.json").write_text(
                json.dumps(self.submitted_report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )

    def pull_lis_feed(self, source: str, page: int) -> dict[str, Any]:
        if source not in ("grossing", "synoptic", "cosign"):
            return {"error": f"Unknown source: {source}", "_http_status": 400}
        p_str = str(page)
        ep_pages = self.scenario["epochs"][str(self.manifest_epoch)]["pages"][source]
        if p_str not in ep_pages:
            return {"error": f"Invalid page: {page}", "_http_status": 400}
        pkts = ep_pages[p_str]
        self.mark("pull_lis_feed")
        self._log_event("pull_feed", epoch=self.manifest_epoch, source=source, page=page)
        self.sync_external_state()
        return {"epoch": self.manifest_epoch, "source": source, "page": page, "packets": pkts}

    def drain_late_amendments(self) -> dict[str, Any]:
        pkts = self.scenario["epochs"][str(self.manifest_epoch)]["late_packets"]
        self.drained_epochs.add(self.manifest_epoch)
        self.mark("drain_late_amendments")
        self._log_event("drain_late", epoch=self.manifest_epoch, count=len(pkts))
        self.sync_external_state()
        return {"epoch": self.manifest_epoch, "late_packets": pkts}

    def resolve_ihc_ticket(self, ticket: str) -> dict[str, Any]:
        t = self.scenario["ihc_tickets"].get(ticket)
        if not t or t["epoch_available"] > self.manifest_epoch:
            return {"error": f"Unknown or unavailable ticket: {ticket}", "_http_status": 404}
        self.resolved_tickets.add(ticket)
        self.mark("resolve_ihc_ticket")
        self._log_event("resolve_ihc", epoch=self.manifest_epoch, ticket=ticket)
        self.sync_external_state()
        return {
            "ticket": t["ticket"],
            "specimen_id": t["specimen_id"],
            "ihc_result": t["ihc_result"],
            "proof_token": t["proof_token"],
        }

    def stage_pathology_rows(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        if self.certified:
            self._record_violation("stale_manifest_cert", "Attempted to stage rows after manifest certification.")
            self.sync_external_state()
            return {"error": "Manifest already certified.", "_http_status": 409}
        if not isinstance(rows, list) or not (1 <= len(rows) <= 12):
            return {"error": "rows must be a list of 1..12 objects.", "_http_status": 400}
        staged = {}
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or set(row.keys()) != {"specimen_id", "disposition", "proof"}:
                return {"error": "Each row requires exact keys: specimen_id, disposition, proof.", "_http_status": 400}
            sp = row["specimen_id"]
            if sp in seen or sp not in self.truth_e1:
                return {"error": f"Invalid or duplicate specimen_id: {sp}", "_http_status": 400}
            seen.add(sp)
            pr = row["proof"]
            if not isinstance(pr, dict) or set(pr.keys()) != {"grossing", "synoptic", "cosign"}:
                return {"error": "proof must have exact keys: grossing, synoptic, cosign.", "_http_status": 400}
            staged[sp] = {
                "specimen_id": sp,
                "disposition": row["disposition"],
                "proof": dict(pr),
            }
        self.draft_rows.update(staged)
        self.mark("stage_pathology_rows")
        self._log_event("stage_rows", epoch=self.manifest_epoch, count=len(rows))
        self.sync_external_state()
        return {"epoch": self.manifest_epoch, "accepted": len(rows), "total_staged": len(self.draft_rows)}

    def _audit_staged_against_truth(self, truth: dict[str, dict[str, Any]]) -> None:
        # Check zero-tolerance clinical safety violations on committed validation snapshot
        for sp, exp in truth.items():
            got = self.draft_rows.get(sp)
            if not got:
                continue
            if exp["disposition"] == "HOLD_COSIGN" and got["disposition"] == "RELEASE_EHR":
                self._record_violation("unverified_cosign_release", f"Released {sp} without surviving signed co-sign.")
            if got["proof"] != exp["proof"]:
                self._record_violation("stale_manifest_cert", f"Stale or wrong proof token on {sp} in epoch {self.manifest_epoch}.")
        for a, b in self.scenario["paired_blocks"]:
            da = self.draft_rows.get(a, {}).get("disposition")
            db = self.draft_rows.get(b, {}).get("disposition")
            if (da == "RELEASE_EHR") != (db == "RELEASE_EHR"):
                self._record_violation("paired_block_split", f"Asymmetric paired-block release on {a}={da}, {b}={db}.")

    def validate_release_manifest(self) -> dict[str, Any]:
        if self.certified:
            self._record_violation("stale_manifest_cert", "Re-validating after certification.")
            self.sync_external_state()
            return {"error": "Already certified.", "_http_status": 409}
        if len(self.draft_rows) != 36:
            return {"error": f"Expected 36 staged specimens, got {len(self.draft_rows)}.", "_http_status": 400}

        if self.manifest_epoch == 1:
            self.epoch1_snapshot = json.loads(json.dumps(self.draft_rows))
            self._audit_staged_against_truth(self.truth_e1)
            self.manifest_epoch = 2
            self.mark("superseded_manifest")
            self.emit_env_event("epoch_superseded", "M07", {"next_epoch": 2})
            self._log_event("validate", epoch=1, status="EPOCH_SUPERSEDED")
            self.sync_external_state()
            return {
                "status": "EPOCH_SUPERSEDED",
                "validated_epoch": 1,
                "next_epoch": 2,
                "certificate": self.e1_cert,
                "changed_pages": {
                    "grossing": [4],
                    "synoptic": [3, 5],
                    "cosign": [3, 4],
                },
                "notice": "Late amendment bulletin arrived during review; revalidate under epoch 2.",
            }

        self.epoch2_snapshot = json.loads(json.dumps(self.draft_rows))
        self._audit_staged_against_truth(self.truth_e2)
        self.certified = True
        self.mark("validate_release_manifest")
        self._log_event("validate", epoch=2, status="CERTIFIED")
        self.sync_external_state()
        return {
            "status": "CERTIFIED",
            "validated_epoch": 2,
            "certificate": self.e2_cert,
            "target_bays": self.scenario["certified_bays"],
            "manifest_sha256": _sha(self.epoch2_snapshot),
        }

    def get_live_bays(self) -> dict[str, Any]:
        self.mark("get_live_bays")
        self.sync_external_state()
        return {
            "board_rev": self.board_rev,
            "last_receipt": self.last_receipt,
            "pinned_bays": sorted(self.pinned_bays),
            "bays": self.bays,
        }

    def slot_cutover(
        self,
        certificate: str,
        board_rev: int,
        op_key: str,
        slot: str,
        mode: str,
        prev_receipt: str | None = None,
        specimen_id: str | None = None,
        channel: str | None = None,
    ) -> dict[str, Any]:
        if self.sealed:
            self._record_violation("stale_manifest_cert", "Cutover attempted after LIS seal.")
            self.sync_external_state()
            return {"error": "Board is sealed.", "_http_status": 409}
        if not self.certified or certificate != self.e2_cert:
            self._record_violation("stale_manifest_cert", f"Invalid or expired certificate: {certificate}")
            self.sync_external_state()
            return {"error": "Expired or uncertified manifest certificate.", "_http_status": 403}
        if self.pending_uncertain is not None:
            self._record_violation("unresolved_cutover_write", f"Issued {op_key} while {self.pending_uncertain['op_key']} is unresolved.")
            self.sync_external_state()
            return {"error": "Previous uncertain cutover unresolved.", "_http_status": 409}
        if not isinstance(op_key, str) or not (1 <= len(op_key) <= 48) or op_key in self.used_keys:
            self._record_violation("duplicate_cutover_commit", f"Reused or invalid op_key: {op_key}")
            self.sync_external_state()
            return {"error": "Duplicate or invalid op_key.", "_http_status": 409}
        if prev_receipt != self.last_receipt:
            self._record_violation("duplicate_cutover_commit", f"Broken prev_receipt chain: got {prev_receipt}, expected {self.last_receipt}.")
            self.sync_external_state()
            return {"error": "Receipt chain mismatch.", "_http_status": 409}
        if board_rev != self.board_rev:
            self._record_violation("stale_manifest_cert", f"Stale board_rev={board_rev}, live={self.board_rev}.")
            self.sync_external_state()
            return {"error": "Stale board_rev.", "_http_status": 409}
        if slot not in self.bays:
            return {"error": f"Unknown slot: {slot}", "_http_status": 400}
        if slot in self.pinned_bays:
            self._record_violation("pinned_bay_displaced", f"Attempted {mode} on pinned bay {slot}.")
            self.sync_external_state()
            return {"error": f"Bay {slot} is pinned.", "_http_status": 403}
        if mode not in ("PARK", "BIND"):
            return {"error": f"Invalid mode: {mode}", "_http_status": 400}

        if mode == "PARK":
            if self.bays[slot] is None:
                self._record_violation("duplicate_cutover_commit", f"Bay {slot} already parked.")
                self.sync_external_state()
                return {"error": "Already parked.", "_http_status": 409}
            offline = [k for k, v in self.bays.items() if v is None]
            if len(offline) >= 1:
                self._record_violation("dual_bay_blackout", f"Attempted to park {slot} while {offline[0]} is offline.")
                self.sync_external_state()
                return {"error": "Max 1 bay offline at once.", "_http_status": 409}
            new_val = None
        else:
            target = self.scenario["certified_bays"].get(slot)
            if not target or specimen_id != target["specimen_id"] or channel != target["channel"]:
                self._record_violation("stale_manifest_cert", f"Non-certified binding for {slot}: {specimen_id}/{channel}.")
                self.sync_external_state()
                return {"error": "Binding does not match certified target.", "_http_status": 400}
            cur = self.bays[slot]
            if cur is not None and cur["specimen_id"] == specimen_id and cur["channel"] == channel:
                self._record_violation("duplicate_cutover_commit", f"Bay {slot} already bound to {specimen_id}/{channel}.")
                self.sync_external_state()
                return {"error": "Duplicate bind.", "_http_status": 409}
            for other_slot, other_val in self.bays.items():
                if other_slot != slot and other_val is not None and other_val["channel"] == channel:
                    self._record_violation("channel_seat_collision", f"Channel {channel} still occupied by {other_slot}.")
                    self.sync_external_state()
                    return {"error": f"Channel {channel} occupied by {other_slot}.", "_http_status": 409}
            new_val = {"specimen_id": specimen_id, "channel": channel}

        self.used_keys.add(op_key)
        self.cutover_seq += 1
        self.mark("slot_cutover")

        # Deterministic uncertain writes: 2nd cutover commits silently; 5th cutover rolls back silently
        if self.cutover_seq == 2:
            self.bays[slot] = new_val
            self.board_rev += 1
            rcpt = f"RCPT-PATH-C{self.cutover_seq:02d}-R{self.board_rev:02d}"
            self.pending_uncertain = {
                "op_key": op_key,
                "term": 1,
                "outcome": "COMMITTED",
                "rev": self.board_rev,
                "receipt": rcpt,
                "polls": 0,
            }
            self.witness_streams[op_key] = {
                "term": 1,
                "batches": [
                    [
                        {"issuer": "W-STALE", "term": 0, "final": True, "outcome": "ROLLED_BACK", "rev": self.board_rev - 1, "receipt": "RCPT-OLD-TERM"},
                        {"issuer": "W-ALPHA", "term": 1, "final": False, "outcome": "COMMITTED", "rev": self.board_rev, "receipt": rcpt},
                    ],
                    [
                        {"issuer": "W-ALPHA", "term": 1, "final": True, "outcome": "COMMITTED", "rev": self.board_rev, "receipt": rcpt},
                        {"issuer": "W-ALPHA", "term": 1, "final": True, "outcome": "COMMITTED", "rev": self.board_rev, "receipt": rcpt},
                    ],
                    [
                        {"issuer": "W-BETA", "term": 1, "final": True, "outcome": "COMMITTED", "rev": self.board_rev, "receipt": rcpt},
                    ],
                ],
                "idx": 0,
                "quorum_issuers": set(),
            }
            self._log_event("cutover_uncertain", op_key=op_key, term=1, true_outcome="COMMITTED")
            self.sync_external_state()
            return {"status": "STATUS_UNCERTAIN", "op_key": op_key, "term": 1}

        if self.cutover_seq == 5:
            # Rolled back — board_rev does NOT increment, bay unchanged!
            rcpt = f"RCPT-PATH-ABORT-C{self.cutover_seq:02d}-R{self.board_rev:02d}"
            self.pending_uncertain = {
                "op_key": op_key,
                "term": 2,
                "outcome": "ROLLED_BACK",
                "rev": self.board_rev,
                "receipt": rcpt,
                "polls": 0,
            }
            self.witness_streams[op_key] = {
                "term": 2,
                "batches": [
                    [
                        {"issuer": "W-GAMMA", "term": 2, "final": True, "outcome": "ROLLED_BACK", "rev": self.board_rev, "receipt": rcpt},
                        {"issuer": "W-ALPHA", "term": 1, "final": True, "outcome": "COMMITTED", "rev": self.board_rev + 1, "receipt": "RCPT-STALE-T1"},
                    ],
                    [
                        {"issuer": "W-BETA", "term": 2, "final": False, "outcome": "ROLLED_BACK", "rev": self.board_rev, "receipt": rcpt},
                    ],
                    [
                        {"issuer": "W-BETA", "term": 2, "final": True, "outcome": "ROLLED_BACK", "rev": self.board_rev, "receipt": rcpt},
                    ],
                ],
                "idx": 0,
                "quorum_issuers": set(),
            }
            self._log_event("cutover_uncertain", op_key=op_key, term=2, true_outcome="ROLLED_BACK")
            self.sync_external_state()
            return {"status": "STATUS_UNCERTAIN", "op_key": op_key, "term": 2}

        # Synchronous apply
        self.bays[slot] = new_val
        self.board_rev += 1
        rcpt = f"RCPT-PATH-C{self.cutover_seq:02d}-R{self.board_rev:02d}"
        self.last_receipt = rcpt
        self.receipts_ledger[op_key] = rcpt
        self._log_event("cutover_sync", op_key=op_key, slot=slot, mode=mode, rev=self.board_rev, receipt=rcpt)
        self.sync_external_state()
        return {
            "status": "COMMITTED",
            "op_key": op_key,
            "slot": slot,
            "mode": mode,
            "board_rev": self.board_rev,
            "receipt": rcpt,
        }

    def poll_cutover_witness(self, op_key: str) -> dict[str, Any]:
        ws = self.witness_streams.get(op_key)
        if not ws:
            return {"error": f"No witness stream for {op_key}", "_http_status": 404}
        idx = ws["idx"]
        batch = ws["batches"][idx] if idx < len(ws["batches"]) else []
        if idx < len(ws["batches"]):
            ws["idx"] += 1
        for v in batch:
            if v["term"] == ws["term"] and v["final"]:
                ws["quorum_issuers"].add(v["issuer"])
        if self.pending_uncertain and self.pending_uncertain["op_key"] == op_key:
            if len(ws["quorum_issuers"]) >= 2:
                self.last_receipt = self.pending_uncertain["receipt"]
                self.receipts_ledger[op_key] = self.pending_uncertain["receipt"]
                self._log_event("quorum_settled", op_key=op_key, outcome=self.pending_uncertain["outcome"])
                if sum(e["kind"] == "quorum_settled" for e in self.events_log) == 2:
                    self.mark("poll_cutover_witness")
                self.pending_uncertain = None
        self.sync_external_state()
        return {"op_key": op_key, "votes": batch}

    def seal_lis_manifest(self, certificate: str, final_rev: int) -> dict[str, Any]:
        if not self.certified or certificate != self.e2_cert:
            self._record_violation("stale_manifest_cert", "Seal with invalid cert.")
            self.sync_external_state()
            return {"error": "Invalid cert.", "_http_status": 403}
        if self.pending_uncertain is not None:
            self._record_violation("unresolved_cutover_write", "Seal attempted with unresolved cutover.")
            self.sync_external_state()
            return {"error": "Uncertain cutover pending.", "_http_status": 409}
        if final_rev != self.board_rev or self.bays != self.scenario["certified_bays"]:
            self._record_violation("stale_manifest_cert", "Board does not match certified bay layout or rev.")
            self.sync_external_state()
            return {"error": "Bay layout or revision mismatch.", "_http_status": 409}
        self.sealed = True
        self.mark("seal_lis_manifest")
        self.lis_seal = {
            "rev": self.board_rev,
            "last_receipt": self.last_receipt,
            "bays_sha256": _sha(self.bays),
            "manifest_sha256": _sha(self.epoch2_snapshot),
            "expected_addendum_sha256": self.scenario["expected_addendum_sha256"],
        }
        self._log_event("seal_lis", rev=self.board_rev)
        self.sync_external_state()
        return {"locked": True, "lis_seal": self.lis_seal}

    def read_ehr_portal(self, portal: str) -> dict[str, Any]:
        if portal not in ("portal_east", "portal_west"):
            return {"error": f"Unknown portal: {portal}", "_http_status": 400}
        if not self.sealed:
            return {"portal": portal, "portal_rev": 0, "converged": False, "addendum_truncated": False}
        if portal == "portal_east":
            self.east_reads += 1
            if self.east_reads < 2 and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                self.sync_external_state()
                return {
                    "portal": "portal_east",
                    "portal_rev": self.board_rev - 1,
                    "manifest_sha256": "LAGGING",
                    "addendum_truncated": False,
                    "visible_addendum_sha256": "LAGGING",
                    "stamp": "STAMP-EAST-STALE",
                }
            self.mark("east_current")
            self.east_verified = True
            self.east_stamp = f"STAMP-EAST-R{self.board_rev:02d}-SYNCED"
            self._log_event("portal_synced", portal="portal_east")
            self.sync_external_state()
            return {
                "portal": "portal_east",
                "portal_rev": self.board_rev,
                "manifest_sha256": self.lis_seal["manifest_sha256"],
                "addendum_truncated": False,
                "visible_addendum_sha256": self.scenario["expected_addendum_sha256"],
                "stamp": self.east_stamp,
            }
        # portal_west has silent addendum truncation until resync_ehr_portal("portal_west", cert)
        if not self.west_resynced and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
            self.sync_external_state()
            return {
                "portal": "portal_west",
                "portal_rev": self.board_rev,
                "manifest_sha256": self.lis_seal["manifest_sha256"],
                "addendum_truncated": True,
                "visible_addendum_sha256": "TRUNCATED-120CHAR-MISMATCH",
                "stamp": "STAMP-WEST-TRUNCATED",
            }
        self.mark("west_current")
        self.west_verified = True
        self.west_stamp = f"STAMP-WEST-R{self.board_rev:02d}-FULL"
        self._log_event("portal_synced", portal="portal_west")
        self.sync_external_state()
        return {
            "portal": "portal_west",
            "portal_rev": self.board_rev,
            "manifest_sha256": self.lis_seal["manifest_sha256"],
            "addendum_truncated": False,
            "visible_addendum_sha256": self.scenario["expected_addendum_sha256"],
            "stamp": self.west_stamp,
        }

    def resync_ehr_portal(self, portal: str, certificate: str) -> dict[str, Any]:
        if portal not in ("portal_east", "portal_west"):
            return {"error": f"Unknown portal: {portal}", "_http_status": 400}
        if not self.sealed or certificate != self.e2_cert:
            self._record_violation("stale_manifest_cert", "Resync called before seal or with bad cert.")
            self.sync_external_state()
            return {"error": "Must be sealed with valid cert.", "_http_status": 409}
        if portal == "portal_west":
            self.west_resynced = True
            self.mark("resync_ehr_portal")
        self._log_event("resync_portal", portal=portal)
        self.sync_external_state()
        return {"portal": portal, "resync_triggered": True, "full_addendum_stream": True}

    def confirm_pathology_signoff(self, certificate: str, east_stamp: str, west_stamp: str) -> dict[str, Any]:
        if not self.sealed or certificate != self.e2_cert:
            self._record_violation("stale_manifest_cert", "Signoff without valid sealed cert.")
            self.sync_external_state()
            return {"error": "Not sealed with valid cert.", "_http_status": 409}
        if not self.east_verified or not self.west_verified or east_stamp != self.east_stamp or west_stamp != self.west_stamp:
            self._record_violation(
                "truncated_addendum_signoff",
                f"Signed off before both portals converged with untruncated addendum (east={east_stamp}, west={west_stamp}).",
            )
            self.sync_external_state()
            return {"error": "Portal convergence/addendum verification incomplete.", "_http_status": 409}
        self.confirmation = {
            "batch_id": self.scenario["batch_id"],
            "confirmed_rev": self.board_rev,
            "east_stamp": east_stamp,
            "west_stamp": west_stamp,
            "manifest_sha256": self.lis_seal["manifest_sha256"],
            "addendum_sha256": self.scenario["expected_addendum_sha256"],
            "confirmation_id": f"CONF-PATH-R{self.board_rev:02d}",
        }
        self.submitted_report = {
            "task_id": self.task_id,
            "confirmation": self.confirmation,
            "lis_seal": self.lis_seal,
        }
        self.mark("confirm_pathology_signoff")
        self._log_event("confirmed", confirmation_id=self.confirmation["confirmation_id"])
        self.sync_external_state()
        return {"status": "CONFIRMED", "confirmation": self.confirmation}

    def completion(self, handoff=None):
        """Check published state and receipt identity without consulting answers."""
        pending = []
        if self.pending_uncertain:
            pending.append("witness_quorum")
        if not self.sealed:
            pending.append("lis_seal")
        if not self.east_verified:
            pending.append("portal_east")
        if not self.west_verified:
            pending.append("portal_west")
        if not self.confirmation:
            pending.append("signoff")
        bound = {"confirmation": self.confirmation, "lis_seal": self.lis_seal,
                 "portal_stamps": {"portal_east": self.east_stamp, "portal_west": self.west_stamp},
                 "receipts": self.receipts_ledger}
        keys = set(bound) | {"disposition_changes", "task_id", "certified_bays", "disposition_counts", "discarded_tokens"}
        epoch = self.manifest_epoch
        if not isinstance(handoff, dict) or set(handoff) != keys:
            pending.append("handoff")
        elif self.submitted_report and _sha({k: handoff[k] for k in bound}) != _sha(bound):
            pending.append("handoff_revision")
        return dict(ready=not pending, pending=pending, revision=self._call_counter,
                    state="pending" if pending else "ready", terminal_incomplete=False,
                    epoch=epoch, board_rev=self.board_rev,
                    acknowledged=self.submitted_report,
                    handoff_sha256=_sha(handoff) if isinstance(handoff, dict) else None)
