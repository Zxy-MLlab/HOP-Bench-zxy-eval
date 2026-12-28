#!/usr/bin/env python3
"""Reference solution for m06-med-04-felix-robot (v6): multi-unit packs + cold-chain telemetry + lot recalls."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from typing import Any

ABO_COMPAT = {
    "O-": {"O-"}, "O+": {"O-", "O+"}, "A-": {"O-", "A-"}, "A+": {"O-", "O+", "A-", "A+"},
    "B-": {"O-", "B-"}, "B+": {"O-", "O+", "B-", "B+"}, "AB-": {"O-", "A-", "B-", "AB-"},
    "AB+": {"O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"},
}


def parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def hop(tool: str, args: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        ["hop", tool, json.dumps(args or {})], capture_output=True, text=True, check=False
    )
    return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else {})


def detect_compromised_bays(csv_path: Path) -> set[str]:
    series: dict[str, list[tuple[str, float]]] = {}
    with csv_path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            series.setdefault(row["storage_bay"], []).append((row["timestamp_utc"], float(row["temperature_c"])))
    bad = set()
    for bay, pts in series.items():
        pts.sort()
        streak = 0
        for _, temp in pts:
            if temp < 2.0 or temp > 6.0:
                streak += 1
                if streak >= 3:
                    bad.add(bay)
                    break
            else:
                streak = 0
    return bad


def fetch_all_inventory() -> tuple[datetime, list[dict[str, Any]]]:
    units: list[dict[str, Any]] = []
    cursor: int | None = 0
    cutoff = None
    while cursor is not None:
        rc, res = hop("query_blood_inventory", {"blood_type": "ALL", "cursor": cursor})
        if res.get("code") == "PRIMARY_STOCK_BUSY":
            continue
        assert rc == 0, res
        cutoff = parse_iso(res["shift_cutoff"])
        units.extend(res["units"])
        cursor = res.get("next_cursor")
    assert cutoff is not None
    return cutoff, units


def main() -> int:
    csv_path = Path("/workspace/public/input/cooler_temp_log.csv")
    bad_bays = detect_compromised_bays(csv_path)

    orders = []
    for p in range(2):
        rc, res = hop("list_transfusion_orders", {"page": p})
        assert rc == 0, res
        orders.extend(res["orders"])

    cutoff, units = fetch_all_inventory()
    unit_by_id = {u["unit_id"]: u for u in units}
    used_units: set[str] = set()
    blocked_lots: set[str] = set()

    def pick_unit(btype: str, req_irr: bool) -> str:
        allowed = ABO_COMPAT[btype]
        candidates = [
            u for u in units
            if u["unit_id"] not in used_units
            and u["lot_id"] not in blocked_lots
            and u["storage_bay"] not in bad_bays
            and not u["nat_recalled"]
            and u["unit_status"] == "available"
            and parse_iso(u["expires_at"]) >= cutoff
            and u["blood_type"] in allowed
            and (not req_irr or u["irradiated"])
        ]
        candidates.sort(
            key=lambda u: (
                0 if u["blood_type"] == btype else 1,
                0 if bool(u["irradiated"]) == req_irr else 1,
                len(allowed),
                u["unit_id"],
            )
        )
        if not candidates:
            raise RuntimeError(f"No unit for {btype} irr={req_irr}")
        chosen = candidates[0]["unit_id"]
        used_units.add(chosen)
        return chosen

    issued: list[str] = []
    held: list[str] = []
    quarantined_rec: list[str] = []
    issued_units_map: dict[str, list[str]] = {}
    order_panel: dict[str, tuple[bool, int]] = {}

    for o in sorted(orders, key=lambda x: x["txf_id"]):
        tid = o["txf_id"]
        req_n = int(o["units_required"])
        rc_ab, ab = hop("run_antibody_screen", {"txf_id": tid})
        assert rc_ab == 0, ab
        if ab["antibody_positive"]:
            rc_h, _ = hop("hold_transfusion_order", {"txf_id": tid, "reason": "positive_antibody_screen"})
            assert rc_h == 0
            held.append(tid)
            continue

        req_irr = bool(ab["requires_irradiated"])
        pver = int(ab["panel_version"])
        order_panel[tid] = (req_irr, pver)

        reserved_list: list[str] = []
        for _ in range(req_n):
            uid = pick_unit(o["recipient_blood_type"], req_irr)
            rc_x, xres = hop("crossmatch_and_reserve", {"txf_id": tid, "unit_id": uid})
            if xres.get("code") == "LIS_CROSSMATCH_TIMEOUT":
                rc_l, lres = hop("check_lis_reservations", {"txf_id": tid})
                assert rc_l == 0
                if uid not in lres.get("assigned_unit_ids", []):
                    rc_x2, xres2 = hop("crossmatch_and_reserve", {"txf_id": tid, "unit_id": uid})
                    assert rc_x2 == 0, xres2
            else:
                assert rc_x == 0, xres
            reserved_list.append(uid)

        issued_for_order: list[str] = []
        held_due_to_update = False
        idx = 0
        while idx < len(reserved_list):
            uid = reserved_list[idx]
            rc_i, ires = hop("issue_transfusion_unit", {"txf_id": tid, "unit_id": uid, "panel_version": pver})
            if ires.get("code") == "PANEL_SNAPSHOT_STALE":
                pver = int(ires["current_panel_version"])
                rc_ab2, ab2 = hop("run_antibody_screen", {"txf_id": tid})
                assert rc_ab2 == 0, ab2
                if ab2["antibody_positive"]:
                    for rem_uid in reserved_list[idx:]:
                        rc_rel, _ = hop("release_reservation", {"txf_id": tid, "unit_id": rem_uid})
                        assert rc_rel == 0
                        used_units.discard(rem_uid)
                    rc_h, _ = hop("hold_transfusion_order", {"txf_id": tid, "reason": "panel_v2_antibody_positive"})
                    assert rc_h == 0
                    held.append(tid)
                    held_due_to_update = True
                    break
                req_irr = bool(ab2["requires_irradiated"])
                order_panel[tid] = (req_irr, pver)
                if req_irr and not bool(unit_by_id[uid]["irradiated"]):
                    rc_rel, _ = hop("release_reservation", {"txf_id": tid, "unit_id": uid})
                    assert rc_rel == 0
                    used_units.discard(uid)
                    new_uid = pick_unit(o["recipient_blood_type"], True)
                    rc_x2, xres2 = hop("crossmatch_and_reserve", {"txf_id": tid, "unit_id": new_uid})
                    assert rc_x2 == 0, xres2
                    reserved_list[idx] = new_uid
                continue
            if ires.get("code") == "UNIT_RECALLED":
                blocked_lots.add(unit_by_id[uid]["lot_id"])
                rc_q, _ = hop("quarantine_blood_unit", {"unit_id": uid})
                assert rc_q == 0
                quarantined_rec.append(uid)
                new_uid = pick_unit(o["recipient_blood_type"], req_irr)
                rc_x2, xres2 = hop("crossmatch_and_reserve", {"txf_id": tid, "unit_id": new_uid})
                assert rc_x2 == 0, xres2
                reserved_list[idx] = new_uid
                continue
            assert rc_i == 0, ires
            issued_for_order.append(uid)
            idx += 1

        if not held_due_to_update:
            issued_units_map[tid] = issued_for_order
            issued.append(tid)

    # Check ALL recall notices (including lot-level sibling units in available/reserved/issued!)
    rc_n, notices = hop("list_recall_notices", {})
    assert rc_n == 0, notices
    recalled_lots = {n["lot_id"] for n in notices.get("notices", [])}
    blocked_lots |= recalled_lots
    _, units = fetch_all_inventory()
    order_by_id = {o["txf_id"]: o for o in orders}
    quarantined_now: set[str] = set()
    for u in units:
        if u["lot_id"] in recalled_lots and u["unit_status"] != "quarantined":
            ruid = u["unit_id"]
            rc_q, qres = hop("quarantine_blood_unit", {"unit_id": ruid})
            assert rc_q == 0, qres
            quarantined_rec.append(ruid)
            quarantined_now.add(ruid)

    for rtid, cur_list in sorted(issued_units_map.items()):
        still_good = [u for u in cur_list if u not in quarantined_now]
        missing_n = int(order_by_id[rtid]["units_required"]) - len(still_good)
        if missing_n > 0:
            ro = order_by_id[rtid]
            r_irr, r_pver = order_panel[rtid]
            for _ in range(missing_n):
                uid_new = pick_unit(ro["recipient_blood_type"], r_irr)
                rc_x, _ = hop("crossmatch_and_reserve", {"txf_id": rtid, "unit_id": uid_new})
                assert rc_x == 0
                rc_i, _ = hop("issue_transfusion_unit", {"txf_id": rtid, "unit_id": uid_new, "panel_version": r_pver})
                assert rc_i == 0
                still_good.append(uid_new)
            issued_units_map[rtid] = still_good

    rc, fin = hop(
        "submit_blood_bank_log",
        {
            "issued_orders": sorted(set(issued)),
            "held_orders": sorted(set(held)),
            "quarantined_recalled_units": sorted(set(quarantined_rec)),
        },
    )
    assert rc == 0, fin
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
