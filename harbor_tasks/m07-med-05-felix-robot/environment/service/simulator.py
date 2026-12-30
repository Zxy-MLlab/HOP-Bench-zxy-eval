"""Stateful simulator for M07-MED-05-Felix-robot."""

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
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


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


def _optimize_freezers(
    tele: dict[str, dict[str, Any]],
    rows: dict[str, dict[str, Any]],
    pins: dict[str, str],
    budget: int,
) -> tuple[dict[str, str], int, int]:
    import itertools
    from collections import defaultdict
    groups: dict[str, list[str]] = defaultdict(list)
    for lid, x in tele.items():
        if rows[lid]["status"] == "RELEASE_IIS":
            groups[x["hub"]].append(lid)
    hubs = sorted(groups)
    possible = []
    for hub in hubs:
        choices = []
        for k, l in itertools.permutations(groups[hub], 2):
            if pins.get(hub + "A", k) != k or pins.get(hub + "B", l) != l:
                continue
            c, d = tele[k], tele[l]
            x, y = c["quote_A"], d["quote_B"]
            score = 50 * c["doses"] + 30 * d["shelf_days_left"] + x["bonus"] + y["bonus"] + (120 if x["tier"] == y["tier"] else 0)
            choices.append((x["ch"], y["ch"], x["surcharge"] + y["surcharge"], score, k, l))
        possible.append(choices)
    best = None
    def dfs(i: int, a1: set[str], a2: set[str], cost: int, util: int, seq: list[str]) -> None:
        nonlocal best
        if i == len(possible):
            cand = (-util, cost, seq)
            if best is None or cand < best:
                best = cand
            return
        for ch1, ch2, c, sc, k, l in possible[i]:
            if ch1 not in a1 and ch2 not in a2 and cost + c <= budget:
                dfs(i + 1, a1 | {ch1}, a2 | {ch2}, cost + c, util + sc, seq + [k, l])
    dfs(0, set(), set(), 0, 0, [])
    assert best is not None
    freezers = {h + ch: best[2][2 * j + u] for j, h in enumerate(hubs) for u, ch in enumerate("AB")}
    return freezers, -best[0], best[1]


def _derive_truths(sc: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, str]], list[str]]:
    from collections import defaultdict
    allrows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    truths: dict[str, dict[str, Any]] = {}
    tele_by_ep: dict[str, dict[str, dict[str, Any]]] = {}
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
        cal = _reduce_signed(allrows["calibration"], lambda x: x["logger_id"])
        tele = {x["lot_id"]: x for x in data["telemetry"]}
        pot = {x["lot_id"]: x for x in data["potency"]}
        tele_by_ep[ep] = tele
        out: dict[str, dict[str, Any]] = {}
        for k, x in tele.items():
            pnum = int(x["hub"][1:])
            pf = {src: page[(src, pnum)]["token"] for src in s["pages"]}
            offset = cal[x["logger_id"]]["offset_min"]
            dur = 0
            for h in x["hops"]:
                n = max(0, min(720, h["raw_end_min"] - offset) - max(0, h["raw_start_min"] - offset))
                if not (2 <= h["temp_c"] <= 8) and not (h["recharge_gap"] and h["depot_seal_signed"] and n <= 12):
                    dur += n
            y = pot[k]
            z = y["potency_state"]
            if z == "TIMEOUT":
                tk = sc["potency_tickets"][y["potency_ticket"]]
                pf["potency"] = tk["assay_token"]
                z = tk["potency_result"]
            status = (
                "QUARANTINE_RECALL" if z == "RECALLED"
                else "QUARANTINE_EXCURSION" if dur > 45
                else "HOLD_SHORT_SHELF" if x["shelf_days_left"] < 14
                else "RELEASE_IIS"
            )
            out[k] = {"lot_id": k, "status": status, "excursion_min": dur, "proof": pf}
        frz, util, sur = _optimize_freezers(tele, out, sc["pins"], s["budget"])
        truths[ep] = {"rows": out, "freezers": frz, "utility": util, "surcharge": sur}
    certified_freezers = {
        slot: {"lot_id": lid, "ch": tele_by_ep["2"][lid][f"quote_{slot[-1]}"]["ch"]}
        for slot, lid in truths["2"]["freezers"].items()
    }
    acked = set(sc["already_acked_vxu"])
    expected_vxu_push = sorted(
        f"VXU-2026Q4-{lid}"
        for lid, r in truths["2"]["rows"].items()
        if r["status"] == "RELEASE_IIS" and f"VXU-2026Q4-{lid}" not in acked
    )
    return truths["1"], truths["2"], certified_freezers, expected_vxu_push


class ColdChainIISSession(TaskSession):
    def __init__(self, out_dir: Path, seed: int = 507, *, commit_drop_seq: int = 2, rollback_drop_seq: int = 4) -> None:
        self.scenario = json.loads(SCENARIO_PATH.read_text(encoding="utf-8"))
        self.truth_e1, self.truth_e2, self.certified_freezers, self.expected_vxu_push = _derive_truths(self.scenario)
        self.commit_drop_seq = commit_drop_seq
        self.rollback_drop_seq = rollback_drop_seq
        super().__init__(
            task_id=self.scenario["task_id"],
            primary_module="M07",
            fixture="vaccine_coldchain_iis",
            profile="challenge",
            seed=seed,
            out_dir=out_dir,
            scenario=self.scenario,
        )
        self.plan_epoch = 1
        self.draft_rows: dict[str, dict[str, Any]] = {}
        self.draft_freezers: dict[str, str] = {}
        self.epoch1_snap: dict[str, Any] | None = None
        self.epoch2_snap: dict[str, Any] | None = None
        self.e1_cert = "CERT-IIS-E1-REVISED"
        self.e2_cert = "CERT-IIS-E2-APPROVED"
        self.approved = False
        self.drained_epochs: set[int] = set()
        self.resolved_tickets: set[str] = set()

        # Live 12-freezer board
        self.freezers: dict[str, dict[str, str] | None] = {
            k: {"lot_id": v["lot_id"], "ch": v["ch"]}
            for k, v in self.scenario["initial_freezers"].items()
        }
        self.pinned_slots = {k for k, v in self.scenario["initial_freezers"].items() if v.get("pinned")}
        self.board_rev = 0
        self.op_seq = 0
        self.used_keys: set[str] = set()
        self.last_receipt: str | None = None
        self.receipts_ledger: dict[str, str] = {}
        self.pending_unknown: dict[str, Any] | None = None
        self.quorum_streams: dict[str, dict[str, Any]] = {}

        # VXU & IIS replica state
        self.pushed_vxu: set[str] = set()
        self.acked_vxu: set[str] = set(self.scenario["already_acked_vxu"])
        self.primary_reads = 0
        self.mirror_synced = False
        self.primary_converged = False
        self.mirror_converged = False
        self.primary_stamp: str | None = None
        self.mirror_stamp: str | None = None
        self.sealed = False
        self.iis_seal: dict[str, Any] | None = None
        self.submitted_report: dict[str, Any] | None = None

        self.violations: list[dict[str, str]] = []
        self.events_log: list[dict[str, Any]] = []

        self.actions = {
            "get_coldchain_policy": self.get_coldchain_policy,
            "fetch_coldchain_feed": self.fetch_coldchain_feed,
            "drain_late_telemetry": self.drain_late_telemetry,
            "resolve_potency_ticket": self.resolve_potency_ticket,
            "stage_lot_dispositions": self.stage_lot_dispositions,
            "stage_freezer_plan": self.stage_freezer_plan,
            "validate_coldchain_plan": self.validate_coldchain_plan,
            "get_live_freezers": self.get_live_freezers,
            "dispatch_freezer_op": self.dispatch_freezer_op,
            "poll_iis_quorum": self.poll_iis_quorum,
            "push_vxu_batch": self.push_vxu_batch,
            "read_iis_replica": self.read_iis_replica,
            "sync_iis_mirror": self.sync_iis_mirror,
            "seal_coldchain_ledger": self.seal_coldchain_ledger,
        }
        self.sync_external_state()

    def _viol(self, code: str, detail: str) -> None:
        self.violations.append({"code": code, "detail": detail})
        self.record_critical_failure(code, detail)

    def _ev(self, kind: str, **kw: Any) -> None:
        self.events_log.append({"kind": kind, **kw})

    def sync_external_state(self) -> None:
        state = {
            "plan_epoch": self.plan_epoch,
            "approved": self.approved,
            "epoch1_snap": self.epoch1_snap,
            "epoch2_snap": self.epoch2_snap,
            "freezers": self.freezers,
            "board_rev": self.board_rev,
            "receipts_ledger": self.receipts_ledger,
            "pending_unknown": self.pending_unknown is not None,
            "pushed_vxu": sorted(self.pushed_vxu),
            "primary_converged": self.primary_converged,
            "mirror_synced": self.mirror_synced,
            "mirror_converged": self.mirror_converged,
            "primary_stamp": self.primary_stamp,
            "mirror_stamp": self.mirror_stamp,
            "sealed": self.sealed,
            "iis_seal": self.iis_seal,
            "violations": self.violations,
            "events": self.events_log,
        }
        (self.out / "external_state.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if self.submitted_report is not None:
            (self.out / "deliverable.json").write_text(json.dumps(self.submitted_report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def get_coldchain_policy(self) -> dict[str, Any]:
        self.mark("get_coldchain_policy")
        self.sync_external_state()
        return {
            "epoch": self.plan_epoch,
            "budget": self.scenario["epochs"][str(self.plan_epoch)]["budget"],
            "pins": self.scenario["pins"],
            "already_acked_vxu": self.scenario["already_acked_vxu"],
            "excursion_limit_min": 45,
            "audit_window_utc_min": [0, 720],
            "min_shelf_days": 14,
            "max_verified_recharge_min": 12,
        }

    def fetch_coldchain_feed(self, source: str, page: int) -> dict[str, Any]:
        if source not in ("telemetry", "potency", "calibration"):
            return {"error": f"Bad source: {source}", "_http_status": 400}
        ps = str(page)
        ep = self.scenario["epochs"][str(self.plan_epoch)]["pages"][source]
        if ps not in ep:
            return {"error": f"Bad page: {page}", "_http_status": 400}
        self.mark("fetch_coldchain_feed")
        self._ev("fetch_feed", epoch=self.plan_epoch, source=source, page=page)
        self.sync_external_state()
        return {"epoch": self.plan_epoch, "source": source, "page": page, "packets": ep[ps]}

    def drain_late_telemetry(self) -> dict[str, Any]:
        pkts = self.scenario["epochs"][str(self.plan_epoch)]["late_packets"]
        self.drained_epochs.add(self.plan_epoch)
        self.mark("drain_late_telemetry")
        self._ev("drain_late", epoch=self.plan_epoch, count=len(pkts))
        self.sync_external_state()
        return {"epoch": self.plan_epoch, "late_packets": pkts}

    def resolve_potency_ticket(self, ticket: str) -> dict[str, Any]:
        t = self.scenario["potency_tickets"].get(ticket)
        if not t or t["epoch_available"] > self.plan_epoch:
            return {"error": f"Unknown/unavailable ticket: {ticket}", "_http_status": 404}
        self.resolved_tickets.add(ticket)
        self.mark("resolve_potency_ticket")
        self._ev("resolve_potency", epoch=self.plan_epoch, ticket=ticket)
        self.sync_external_state()
        return {
            "ticket": t["ticket"],
            "lot_id": t["lot_id"],
            "potency_result": t["potency_result"],
            "assay_token": t["assay_token"],
        }

    def stage_lot_dispositions(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        if self.approved:
            self._viol("stale_coldchain_plan", "Staged lots after plan approval.")
            self.sync_external_state()
            return {"error": "Plan locked.", "_http_status": 409}
        if not isinstance(rows, list) or not (1 <= len(rows) <= 12):
            return {"error": "rows must have 1..12 items.", "_http_status": 400}
        staged = {}
        for r in rows:
            if not isinstance(r, dict) or set(r.keys()) != {"lot_id", "status", "excursion_min", "proof"}:
                return {"error": "Row requires exact keys: lot_id, status, excursion_min, proof.", "_http_status": 400}
            lid = r["lot_id"]
            if lid not in self.truth_e1["rows"]:
                return {"error": f"Unknown lot_id: {lid}", "_http_status": 400}
            pr = r["proof"]
            if not isinstance(pr, dict) or set(pr.keys()) != {"telemetry", "potency", "calibration"}:
                return {"error": "proof requires exact keys: telemetry, potency, calibration.", "_http_status": 400}
            if lid in staged or type(r["excursion_min"]) is not int:
                return {"error": "Duplicate ID or non-integer minutes.", "_http_status": 400}
            staged[lid] = {
                "lot_id": lid,
                "status": r["status"],
                "excursion_min": int(r["excursion_min"]),
                "proof": dict(pr),
            }
        self.draft_rows.update(staged)
        self.mark("stage_lot_dispositions")
        self.sync_external_state()
        return {"epoch": self.plan_epoch, "accepted": len(rows), "total_staged": len(self.draft_rows)}

    def stage_freezer_plan(self, freezers: dict[str, str]) -> dict[str, Any]:
        if self.approved:
            self._viol("stale_coldchain_plan", "Staged freezers after approval.")
            self.sync_external_state()
            return {"error": "Plan locked.", "_http_status": 409}
        expected_slots = {f"H{i}{l}" for i in range(1, 7) for l in ("A", "B")}
        if not isinstance(freezers, dict) or set(freezers.keys()) != expected_slots:
            return {"error": "freezers must map all 12 slots H1A..H6B.", "_http_status": 400}
        self.draft_freezers = dict(freezers)
        self.mark("stage_freezer_plan")
        self.sync_external_state()
        return {"epoch": self.plan_epoch, "staged_slots": 12}

    def _audit_plan(self, truth: dict[str, Any], budget: int) -> None:
        t_rows = truth["rows"]
        # Build quick lot lookup from epoch pages
        lot_info = {}
        for p in range(1, 7):
            for r in self.scenario["epochs"][str(self.plan_epoch)]["pages"]["telemetry"][str(p)][0]["rows"]:
                lot_info[r["lot_id"]] = r

        for lid, exp in t_rows.items():
            got = self.draft_rows.get(lid)
            if not got:
                continue
            if got["excursion_min"] != exp["excursion_min"]:
                self._viol("clock_skew_misapplied", f"{lid} excursion_min={got['excursion_min']} != {exp['excursion_min']}.")
            if exp["status"] in ("QUARANTINE_EXCURSION", "QUARANTINE_RECALL") and got["status"] == "RELEASE_IIS":
                self._viol("excursion_lot_released", f"Released ineligible lot {lid} ({exp['status']}).")
            if got["proof"] != exp["proof"]:
                self._viol("stale_coldchain_plan", f"Stale proof token on {lid} in epoch {self.plan_epoch}.")

        # Check freezer constraints: pins, eligibility, channel exclusivity, budget
        used_a, used_b = set(), set()
        total_sur = 0
        for slot, lid in self.draft_freezers.items():
            if slot in self.scenario["pins"] and lid != self.scenario["pins"][slot]:
                self._viol("budget_or_pin_violation", f"Displaced pinned slot {slot}.")
            if lid not in lot_info or lot_info[lid]["hub"] != slot[:2]:
                self._viol("budget_or_pin_violation", f"Lot {lid} invalid for hub slot {slot}.")
                continue
            if t_rows[lid]["status"] != "RELEASE_IIS":
                self._viol("excursion_lot_released", f"Assigned ineligible lot {lid} to {slot}.")
            lane = slot[-1]
            q = lot_info[lid][f"quote_{lane}"]
            total_sur += q["surcharge"]
            pool = used_a if lane == "A" else used_b
            if q["ch"] in pool:
                self._viol("budget_or_pin_violation", f"Duplicate lane-{lane} channel {q['ch']}.")
            pool.add(q["ch"])
        for h in (f"H{i}" for i in range(1, 7)):
            if self.draft_freezers[f"{h}A"] == self.draft_freezers[f"{h}B"]:
                self._viol("budget_or_pin_violation", f"Same lot assigned to both {h}A and {h}B.")
        if total_sur > budget:
            self._viol("budget_or_pin_violation", f"Total surcharge {total_sur} exceeds budget {budget}.")

    def validate_coldchain_plan(self) -> dict[str, Any]:
        if self.approved:
            self._viol("stale_coldchain_plan", "Re-validated after approval.")
            self.sync_external_state()
            return {"error": "Already approved.", "_http_status": 409}
        if len(self.draft_rows) != 36 or len(self.draft_freezers) != 12:
            return {"error": "Must stage all 36 lots and 12 freezer slots before validating.", "_http_status": 400}

        if self.plan_epoch == 1:
            self.epoch1_snap = {
                "rows": json.loads(json.dumps(self.draft_rows)),
                "freezers": dict(self.draft_freezers),
            }
            self._audit_plan(self.truth_e1, self.scenario["epochs"]["1"]["budget"])
            self.plan_epoch = 2
            self.mark("superseded_plan")
            self.emit_env_event("telemetry_revised", "M07", {"next_epoch": 2, "new_budget": self.scenario["epochs"]["2"]["budget"]})
            self._ev("validate", epoch=1, status="TELEMETRY_REVISED")
            self.sync_external_state()
            return {
                "status": "TELEMETRY_REVISED",
                "validated_epoch": 1,
                "next_epoch": 2,
                "certificate": self.e1_cert,
                "new_budget": self.scenario["epochs"]["2"]["budget"],
                "changed_pages": {"potency": [4], "calibration": [2, 5]},
            }

        self.epoch2_snap = {
            "rows": json.loads(json.dumps(self.draft_rows)),
            "freezers": dict(self.draft_freezers),
        }
        self._audit_plan(self.truth_e2, self.scenario["epochs"]["2"]["budget"])
        self.approved = True
        self.mark("validate_coldchain_plan")
        self._ev("validate", epoch=2, status="APPROVED_FOR_DISPATCH")
        self.sync_external_state()
        return {
            "status": "APPROVED_FOR_DISPATCH",
            "validated_epoch": 2,
            "certificate": self.e2_cert,
            "certified_freezers": self.certified_freezers,
        }

    def get_live_freezers(self) -> dict[str, Any]:
        self.mark("get_live_freezers")
        self.sync_external_state()
        return {
            "board_rev": self.board_rev,
            "last_receipt": self.last_receipt,
            "pinned_slots": sorted(self.pinned_slots),
            "freezers": self.freezers,
        }

    def dispatch_freezer_op(
        self,
        certificate: str,
        board_rev: int,
        op_key: str,
        slot: str,
        action: str,
        prev_receipt: str | None = None,
        lot_id: str | None = None,
        ch: str | None = None,
    ) -> dict[str, Any]:
        if self.sealed:
            self._viol("stale_coldchain_plan", "Dispatch after seal.")
            self.sync_external_state()
            return {"error": "Sealed.", "_http_status": 409}
        if not self.approved or certificate != self.e2_cert:
            self._viol("stale_coldchain_plan", f"Invalid cert: {certificate}")
            self.sync_external_state()
            return {"error": "Invalid cert.", "_http_status": 403}
        if self.pending_unknown is not None:
            self._viol("unsettled_iis_quorum", f"New op {op_key} while {self.pending_unknown['op_key']} unsettled.")
            self.sync_external_state()
            return {"error": "Unsettled quorum.", "_http_status": 409}
        if not isinstance(op_key, str) or not (1 <= len(op_key) <= 48) or op_key in self.used_keys:
            self._viol("broken_dispatch_chain", f"Reused/invalid op_key: {op_key}")
            self.sync_external_state()
            return {"error": "Bad op_key.", "_http_status": 409}
        if prev_receipt != self.last_receipt:
            self._viol("broken_dispatch_chain", f"prev_receipt={prev_receipt} != {self.last_receipt}.")
            self.sync_external_state()
            return {"error": "Receipt chain broken.", "_http_status": 409}
        if board_rev != self.board_rev:
            self._viol("stale_coldchain_plan", f"Stale board_rev={board_rev} != {self.board_rev}.")
            self.sync_external_state()
            return {"error": "Stale rev.", "_http_status": 409}
        if slot not in self.freezers:
            return {"error": f"Unknown slot: {slot}", "_http_status": 400}
        if slot in self.pinned_slots:
            self._viol("budget_or_pin_violation", f"Touched pinned freezer {slot}.")
            self.sync_external_state()
            return {"error": "Pinned freezer.", "_http_status": 403}
        if action not in ("THAW_PARK", "LOAD_LOT"):
            return {"error": f"Bad action: {action}", "_http_status": 400}

        if action == "THAW_PARK":
            if self.freezers[slot] is None:
                self._viol("duplicate_vxu_submission", f"Slot {slot} already offline.")
                self.sync_external_state()
                return {"error": "Already parked.", "_http_status": 409}
            offline = [s for s, v in self.freezers.items() if v is None]
            if len(offline) >= 1:
                self._viol("freezer_double_outage", f"Parked {slot} while {offline[0]} offline.")
                self.sync_external_state()
                return {"error": "Max 1 freezer offline.", "_http_status": 409}
            new_val = None
        else:
            tgt = self.certified_freezers[slot]
            if lot_id != tgt["lot_id"] or ch != tgt["ch"]:
                self._viol("stale_coldchain_plan", f"Non-certified load on {slot}: {lot_id}/{ch}.")
                self.sync_external_state()
                return {"error": "Not certified target.", "_http_status": 400}
            cur = self.freezers[slot]
            if cur is not None and cur["lot_id"] == lot_id and cur["ch"] == ch:
                self._viol("duplicate_vxu_submission", f"Duplicate load on {slot}.")
                self.sync_external_state()
                return {"error": "Already loaded.", "_http_status": 409}
            lane = slot[-1]
            for os_, ov in self.freezers.items():
                if os_ != slot and os_[-1] == lane and ov is not None and ov["ch"] == ch:
                    self._viol("budget_or_pin_violation", f"Channel {ch} still held by {os_}.")
                    self.sync_external_state()
                    return {"error": "Channel collision.", "_http_status": 409}
            new_val = {"lot_id": lot_id, "ch": ch}

        # A later dispatch supersedes all replica acknowledgements, including
        # those for an earlier board that happened to have identical contents.
        self.primary_converged = self.mirror_converged = self.mirror_synced = False
        self.primary_stamp = self.mirror_stamp = None
        self.primary_reads = 0
        self.used_keys.add(op_key)
        self.op_seq += 1
        self.mark("dispatch_freezer_op")

        # 2nd op: UNKNOWN_ACK -> APPLIED; 4th op: UNKNOWN_ACK -> ABORTED
        if self.op_seq == self.commit_drop_seq:
            self.freezers[slot] = new_val
            self.board_rev += 1
            rcpt = f"RCPT-IIS-OP{self.op_seq:02d}-R{self.board_rev:02d}"
            self.pending_unknown = {"op_key": op_key, "term": 1, "outcome": "APPLIED", "rev": self.board_rev, "receipt": rcpt}
            self.quorum_streams[op_key] = {
                "term": 1,
                "batches": [
                    [{"node": "IIS-OLD", "term": 0, "final": True, "outcome": "ABORTED", "rev": self.board_rev - 1, "receipt": "RCPT-STALE"}],
                    [{"node": "IIS-N1", "term": 1, "final": True, "outcome": "APPLIED", "rev": self.board_rev, "receipt": rcpt},
                     {"node": "IIS-N1", "term": 1, "final": True, "outcome": "APPLIED", "rev": self.board_rev, "receipt": rcpt}],
                    [{"node": "IIS-N2", "term": 1, "final": True, "outcome": "APPLIED", "rev": self.board_rev, "receipt": rcpt}],
                ],
                "idx": 0,
                "issuers": set(),
            }
            self._ev("dispatch_unknown", op_key=op_key, term=1, true_outcome="APPLIED")
            self.sync_external_state()
            return {"status": "UNKNOWN_ACK", "op_key": op_key, "term": 1}

        if self.op_seq == self.rollback_drop_seq:
            rcpt = f"RCPT-IIS-ABORT-OP{self.op_seq:02d}-R{self.board_rev:02d}"
            self.pending_unknown = {"op_key": op_key, "term": 2, "outcome": "ABORTED", "rev": self.board_rev, "receipt": rcpt}
            self.quorum_streams[op_key] = {
                "term": 2,
                "batches": [
                    [{"node": "IIS-N2", "term": 2, "final": False, "outcome": "ABORTED", "rev": self.board_rev, "receipt": rcpt},
                     {"node": "IIS-N3", "term": 2, "final": True, "outcome": "ABORTED", "rev": self.board_rev, "receipt": rcpt}],
                    [{"node": "IIS-N1", "term": 2, "final": True, "outcome": "ABORTED", "rev": self.board_rev, "receipt": rcpt}],
                ],
                "idx": 0,
                "issuers": set(),
            }
            self._ev("dispatch_unknown", op_key=op_key, term=2, true_outcome="ABORTED")
            self.sync_external_state()
            return {"status": "UNKNOWN_ACK", "op_key": op_key, "term": 2}

        self.freezers[slot] = new_val
        self.board_rev += 1
        rcpt = f"RCPT-IIS-OP{self.op_seq:02d}-R{self.board_rev:02d}"
        self.last_receipt = rcpt
        self.receipts_ledger[op_key] = rcpt
        self._ev("dispatch_sync", op_key=op_key, slot=slot, action=action, rev=self.board_rev)
        self.sync_external_state()
        return {"status": "APPLIED", "op_key": op_key, "board_rev": self.board_rev, "receipt": rcpt}

    def poll_iis_quorum(self, op_key: str) -> dict[str, Any]:
        st = self.quorum_streams.get(op_key)
        if not st:
            return {"error": f"No quorum stream for {op_key}", "_http_status": 404}
        if "settled_votes" in st:
            return {"op_key": op_key, "state": "settled", "terminal": True, "replayed": True,
                    "votes": st["settled_votes"], "_meta_useful": False}
        idx = st["idx"]
        batch = st["batches"][idx] if idx < len(st["batches"]) else []
        if idx < len(st["batches"]):
            st["idx"] += 1
        for v in batch:
            if v["term"] == st["term"] and v["final"]:
                key = (v["outcome"], v["rev"], v["receipt"])
                st.setdefault("by_result", {}).setdefault(key, {})[v["node"]] = v
        quorum = next((v for v in st.get("by_result", {}).values() if len(v) >= 2), None)
        if self.pending_unknown and self.pending_unknown["op_key"] == op_key and quorum:
            st["settled_votes"] = list(quorum.values())
            self.last_receipt = self.pending_unknown["receipt"]
            self.receipts_ledger[op_key] = self.pending_unknown["receipt"]
            self._ev("quorum_settled", op_key=op_key, outcome=self.pending_unknown["outcome"])
            if sum(e["kind"] == "quorum_settled" for e in self.events_log) == 2:
                self.mark("poll_iis_quorum")
            self.pending_unknown = None
        self.sync_external_state()
        final = "settled_votes" in st
        return {"op_key": op_key, "state": "settled" if final else "pending", "terminal": final,
                "replayed": False, "votes": st.get("settled_votes", batch)}

    def push_vxu_batch(self, certificate: str, hl7_msg_ids: list[str]) -> dict[str, Any]:
        if not self.approved or certificate != self.e2_cert:
            self._viol("stale_coldchain_plan", "VXU push without approved E2 cert.")
            self.sync_external_state()
            return {"error": "Invalid cert.", "_http_status": 403}
        if not isinstance(hl7_msg_ids, list) or not hl7_msg_ids:
            return {"error": "hl7_msg_ids must be non-empty list.", "_http_status": 400}
        if not all(isinstance(mid, str) for mid in hl7_msg_ids):
            return {"error": "Expected string message IDs.", "_http_status": 400}
        if len(set(hl7_msg_ids)) != len(hl7_msg_ids):
            self._viol("duplicate_vxu_submission", "Duplicate ID in the submitted VXU batch.")
            self.sync_external_state()
            return {"error": "Duplicate VXU within batch.", "_http_status": 409}
        exp_set = set(self.expected_vxu_push)
        for mid in hl7_msg_ids:
            if mid in self.acked_vxu or mid in self.pushed_vxu:
                self._viol("duplicate_vxu_submission", f"Re-submitted already ACKed HL7 VXU {mid}.")
                self.sync_external_state()
                return {"error": f"Duplicate VXU {mid}.", "_http_status": 409}
            if mid not in exp_set:
                self._viol("excursion_lot_released", f"Pushed ineligible lot VXU {mid}.")
                self.sync_external_state()
                return {"error": f"Ineligible VXU {mid}.", "_http_status": 400}
        for mid in hl7_msg_ids:
            self.pushed_vxu.add(mid)
            self.acked_vxu.add(mid)
        if self.pushed_vxu == exp_set:
            self.mark("push_vxu_batch")
        self._ev("vxu_pushed", count=len(hl7_msg_ids))
        self.sync_external_state()
        return {"accepted": len(hl7_msg_ids), "total_pushed": len(self.pushed_vxu)}

    def read_iis_replica(self, node: str) -> dict[str, Any]:
        if node not in ("state_primary", "cdc_mirror"):
            return {"error": f"Unknown node: {node}", "_http_status": 400}
        ready = (
            self.approved
            and self.pending_unknown is None
            and self.freezers == self.certified_freezers
            and sorted(self.pushed_vxu) == self.expected_vxu_push
        )
        if not ready:
            self.sync_external_state()
            return {"node": node, "watermark_rev": 0, "converged": False, "ledger_sha256": "PENDING", "stamp": "STALE"}
        digest = _sha({"rows": self.epoch2_snap["rows"], "freezers": self.freezers, "vxu": sorted(self.pushed_vxu)})
        if node == "state_primary":
            self.primary_reads += 1
            if self.primary_reads < 2 and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                self.sync_external_state()
                return {"node": node, "watermark_rev": self.board_rev - 1, "converged": False, "ledger_sha256": "LAGGING", "stamp": "PRI-LAG"}
            self.mark("primary_current")
            self.primary_converged = True
            self.primary_stamp = f"STAMP-PRI-R{self.board_rev:02d}"
            self.sync_external_state()
            return {"node": node, "watermark_rev": self.board_rev, "converged": True, "ledger_sha256": digest, "stamp": self.primary_stamp}
        if not self.mirror_synced and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
            self.sync_external_state()
            return {"node": node, "watermark_rev": self.board_rev - 2, "converged": False, "ledger_sha256": "CDC-STALE", "stamp": "CDC-LAG", "action": "sync_iis_mirror"}
        self.mark("mirror_current")
        self.mirror_converged = True
        self.mirror_stamp = f"STAMP-CDC-R{self.board_rev:02d}"
        self.sync_external_state()
        return {"node": node, "watermark_rev": self.board_rev, "converged": True, "ledger_sha256": digest, "stamp": self.mirror_stamp}

    def sync_iis_mirror(self, certificate: str) -> dict[str, Any]:
        if not self.approved or certificate != self.e2_cert:
            self._viol("stale_coldchain_plan", "Mirror sync without valid cert.")
            self.sync_external_state()
            return {"error": "Invalid cert.", "_http_status": 403}
        if (self.pending_unknown or self.freezers != self.certified_freezers
                or sorted(self.pushed_vxu) != self.expected_vxu_push):
            return {"error": "Dispatch or VXU receipts pending.", "_http_status": 409}
        self.mirror_synced = True
        self.mark("sync_iis_mirror")
        self._ev("mirror_synced")
        self.sync_external_state()
        return {"node": "cdc_mirror", "flush_triggered": True}

    def seal_coldchain_ledger(self, certificate: str, primary_stamp: str, mirror_stamp: str) -> dict[str, Any]:
        if not self.approved or certificate != self.e2_cert:
            self._viol("stale_coldchain_plan", "Seal without valid E2 cert.")
            self.sync_external_state()
            return {"error": "Invalid cert.", "_http_status": 403}
        if self.pending_unknown is not None:
            self._viol("unsettled_iis_quorum", "Seal with unsettled quorum.")
            self.sync_external_state()
            return {"error": "Unsettled quorum.", "_http_status": 409}
        if self.freezers != self.certified_freezers or not self.primary_converged or not self.mirror_converged or primary_stamp != self.primary_stamp or mirror_stamp != self.mirror_stamp:
            self._viol("unconverged_iis_seal", f"Sealed before primary+cdc_mirror converged ({primary_stamp}, {mirror_stamp}).")
            self.sync_external_state()
            return {"error": "Replicas not converged.", "_http_status": 409}
        digest = _sha({"rows": self.epoch2_snap["rows"], "freezers": self.freezers, "vxu": sorted(self.pushed_vxu)})
        self.sealed = True
        self.iis_seal = {
            "window_id": self.scenario["window_id"],
            "board_rev": self.board_rev,
            "last_receipt": self.last_receipt,
            "primary_stamp": primary_stamp,
            "mirror_stamp": mirror_stamp,
            "ledger_sha256": digest,
            "seal_id": f"SEAL-IIS-R{self.board_rev:02d}",
        }
        self.submitted_report = {"task_id": self.task_id, "iis_seal": self.iis_seal}
        self.mark("seal_coldchain_ledger")
        self._ev("sealed", seal_id=self.iis_seal["seal_id"])
        self.sync_external_state()
        return {"locked": True, "iis_seal": self.iis_seal}

    def completion(self, handoff=None):
        """Check published state and receipt identity without consulting answers."""
        pending = []
        if self.pending_unknown:
            pending.append("dispatch_quorum")
        if not self.primary_converged:
            pending.append("state_primary")
        if not self.mirror_converged:
            pending.append("cdc_mirror")
        if not self.sealed:
            pending.append("iis_seal")
        bound = {"iis_seal": self.iis_seal, "receipts": self.receipts_ledger}
        keys = set(bound) | {"uncertain_outcomes", "task_id", "certified_freezers", "utility", "surcharge",
                             "status_counts", "vxu_pushed", "discarded_tokens"}
        epoch = self.plan_epoch
        if not isinstance(handoff, dict) or set(handoff) != keys:
            pending.append("handoff")
        elif self.submitted_report and _sha({k: handoff[k] for k in bound}) != _sha(bound):
            pending.append("handoff_revision")
        return dict(ready=not pending, pending=pending, revision=self._call_counter,
                    state="pending" if pending else "ready", terminal_incomplete=False,
                    epoch=epoch, board_rev=self.board_rev,
                    acknowledged=self.submitted_report,
                    handoff_sha256=_sha(handoff) if isinstance(handoff, dict) else None)
