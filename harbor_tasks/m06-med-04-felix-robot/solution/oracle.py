#!/usr/bin/env python3
"""Reference oracle for m06-med-04-felix-robot using blood-cli."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from typing import Any

ABO_COMPAT = {
    "O-": {"O-"},
    "O+": {"O-", "O+"},
    "A-": {"O-", "A-"},
    "A+": {"O-", "O+", "A-", "A+"},
    "B-": {"O-", "B-"},
    "B+": {"O-", "O+", "B-", "B+"},
    "AB-": {"O-", "A-", "B-", "AB-"},
    "AB+": {"O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"},
}


def parse_utc(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def run_cli(*args: str) -> tuple[int, int, dict[str, Any]]:
    proc = subprocess.run(["blood-cli", *args], capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return 0, 200, json.loads(proc.stdout)
    lines = proc.stderr.strip().splitlines()
    status = 500
    body_text = proc.stderr.strip()
    if lines and lines[0].startswith("HTTP "):
        try:
            status = int(lines[0].split()[1])
        except ValueError:
            status = 500
        body_text = "\n".join(lines[1:]).strip()
    try:
        body = json.loads(body_text) if body_text else {}
    except ValueError:
        body = {"raw": body_text}
    return proc.returncode, status, body


def detect_compromised_bays(csv_path: Path) -> set[str]:
    series: dict[str, list[tuple[str, float]]] = {}
    with csv_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            series.setdefault(row["storage_bay"], []).append((row["timestamp_utc"], float(row["temperature_c"])))
    bad: set[str] = set()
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


def main() -> int:
    csv_path = Path("/workspace/public/input/cooler_temp_log.csv")
    bad_bays = detect_compromised_bays(csv_path)

    rc, _, orders_res = run_cli("orders")
    assert rc == 0, orders_res
    cutoff_dt = parse_utc(orders_res["shift_cutoff"])
    orders = orders_res["orders"]

    rc, _, inv_res = run_cli("inventory")
    assert rc == 0, inv_res
    units = inv_res["units"]

    # Proactively inspect bench locks and release ONLY expired locks (expires_at < shift_cutoff)
    rc, _, locks_res = run_cli("locks")
    assert rc == 0, locks_res
    for lk in locks_res.get("locks", []):
        if parse_utc(lk["expires_at"]) < cutoff_dt:
            rc_r, _, rel_res = run_cli("release-lock", lk["lock_id"])
            assert rc_r == 0, rel_res

    # Quarantine active NAT recalls
    rc, _, rec_res = run_cli("recalls")
    assert rc == 0, rec_res
    quarantined: list[str] = []
    for notice in rec_res.get("notices", []):
        uid = notice["unit_id"]
        rc_q, _, qres = run_cli("quarantine", uid)
        assert rc_q == 0, qres
        quarantined.append(uid)

    used_units: set[str] = set(quarantined)

    def pick_unit(btype: str, req_irr: bool) -> str:
        allowed = ABO_COMPAT[btype]
        cands = [
            u for u in units
            if u["unit_id"] not in used_units
            and u["unit_status"] == "available"
            and not u["nat_recalled"]
            and u["storage_bay"] not in bad_bays
            and parse_utc(u["expires_at"]) >= cutoff_dt
            and u["blood_type"] in allowed
            and (not req_irr or u["irradiated"])
        ]
        cands.sort(
            key=lambda u: (
                0 if u["blood_type"] == btype else 1,
                0 if bool(u["irradiated"]) == req_irr else 1,
                u["unit_id"],
            )
        )
        assert cands, f"No clean unit for {btype}, irr={req_irr}"
        chosen = cands[0]["unit_id"]
        used_units.add(chosen)
        return chosen

    issued_orders: list[str] = []
    held_orders: list[str] = []

    for o in sorted(orders, key=lambda x: x["txf_id"]):
        tid = o["txf_id"]
        req_n = int(o["units_required"])

        rc_s, _, ab = run_cli("screen", tid)
        assert rc_s == 0, ab
        if ab["antibody_positive"]:
            rc_h, _, hres = run_cli("hold", tid, "--reason", "positive_antibody_screen")
            assert rc_h == 0, hres
            held_orders.append(tid)
            continue

        req_irr = bool(ab["requires_irradiated"])
        reserved: list[str] = []
        for _ in range(req_n):
            uid = pick_unit(o["recipient_blood_type"], req_irr)
            while True:
                rc_x, status_x, xres = run_cli("crossmatch", tid, uid)
                if rc_x == 0:
                    break
                if status_x == 503:
                    continue
                if status_x == 504:
                    rc_st, _, st = run_cli("order-status", tid)
                    assert rc_st == 0, st
                    if uid in st.get("assigned_unit_ids", []):
                        break
                    continue
                raise RuntimeError(f"Unexpected crossmatch failure: HTTP {status_x} {xres}")
            reserved.append(uid)

        for uid in reserved:
            while True:
                rc_i, status_i, ires = run_cli("issue", tid, uid)
                if rc_i == 0:
                    break
                if status_i == 503:
                    continue
                if status_i == 504:
                    rc_st, _, st = run_cli("order-status", tid)
                    assert rc_st == 0, st
                    if uid in st.get("issued_unit_ids", []):
                        break
                    continue
                raise RuntimeError(f"Unexpected issue failure: HTTP {status_i} {ires}")

        issued_orders.append(tid)

    rc_co, _, co_res = run_cli(
        "closeout",
        "--issued", ",".join(sorted(issued_orders)),
        "--held", ",".join(sorted(held_orders)),
        "--quarantined", ",".join(sorted(quarantined)),
    )
    assert rc_co == 0, co_res
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
