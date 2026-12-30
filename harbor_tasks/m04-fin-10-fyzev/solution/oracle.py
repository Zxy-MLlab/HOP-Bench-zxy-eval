#!/usr/bin/env python3
"""Reference oracle for m04-fin-10-fyzev."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def cli(*args: str) -> dict:
    out = subprocess.check_output(["/usr/local/bin/sn-archive", *args], text=True)
    return json.loads(out)


def main() -> None:
    notes = {n["note_id"]: dict(n) for n in cli("catalog")["notes"]}
    fx = cli("fx-fixes")["usd_per_1000_local"]
    ko: set[str] = set()

    for b in ("B1", "B2", "B3", "B4"):
        for rec in cli("stream", b)["records"]:
            if rec.get("record_type") != "COUPON_RESET_DIRECTIVE":
                continue
            nid, rule = rec["note_id"], rec["rule"]
            if rule in ("STEP_UP", "STEP_DOWN"):
                notes[nid]["coupon_bps"] += int(rec["delta_bps"])
            elif rule == "PRINCIPAL_AMORTIZE":
                notes[nid]["principal_k"] += int(rec["delta_principal_k"])
            elif rule == "BARRIER_KNOCKOUT":
                ko.add(nid)

    active = sorted(nid for nid in notes if nid not in ko)
    coupons = {
        nid: (notes[nid]["principal_k"] * notes[nid]["coupon_bps"] * fx[notes[nid]["ccy"]]) // 10000
        for nid in active
    }
    total = sum(coupons.values())
    sealed = cli("seal", "--active-notes", ",".join(active), "--total-coupon-usd", str(total))

    report = {
        "task_id": "m04-fin-10-fyzev",
        "active_notes": active,
        "knocked_out_notes": sorted(ko),
        "coupon_usd_by_note": coupons,
        "total_coupon_usd": total,
        "seal": sealed["seal"],
    }
    Path("/workspace/structured_note_resets.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
