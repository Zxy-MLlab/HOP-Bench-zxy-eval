#!/usr/bin/env python3
"""Reference solution for m06-fin-05-felix-robot."""

from __future__ import annotations

import json
import subprocess
from typing import Any


def hop(tool: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(["hop", tool, json.dumps(args)], capture_output=True, text=True, check=False)
    return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else {})


def main() -> int:
    all_tranches = []
    cursor = 0
    while True:
        rc, res = hop("fetch_covenant_schedule", {"cursor": cursor})
        assert rc == 0, res
        all_tranches.extend(res["items"])
        if res.get("next_cursor") is None:
            break
        cursor = int(res["next_cursor"])

    released, suspended, unwound = [], [], []
    tot_released = 0.0
    amounts: dict[str, float] = {}
    slice_banks: dict[str, list[str]] = {}

    for item in sorted(all_tranches, key=lambda x: x["tranche_id"]):
        tid = item["tranche_id"]
        rc, t = hop("get_tranche_terms", {"tranche_id": tid})
        assert rc == 0, t
        amounts[tid] = float(t["drawdown_usd"])
        slice_banks[tid] = [s["bank"] for s in t["slices"]]

        if t["restricted_flag"] or float(t["dscr"]) < 1.25 or float(t["leverage_ratio"]) > 4.0:
            rc_s, _ = hop("suspend_tranche_drawdown", {"tranche_id": tid, "reason": "covenant_or_restriction"})
            assert rc_s == 0
            suspended.append(tid)
            continue

        aborted = False
        funded_banks: list[str] = []
        for s in t["slices"]:
            bank = s["bank"]
            exp = float(s["expected_usd"])
            rc_d, dres = hop("debit_lender_slice", {"tranche_id": tid, "bank": bank, "amount_usd": exp})
            if dres.get("code") in ("LENDER_TIMEOUT", "ESCROW_GATEWAY_TIMEOUT"):
                rc_chk, chk = hop("get_escrow_slices", {"tranche_id": tid})
                assert rc_chk == 0, chk
                b_state = next(x for x in chk["slices"] if x["bank"] == bank)["slice_state"]
                if b_state != "funded":
                    rc_d2, dres2 = hop("debit_lender_slice", {"tranche_id": tid, "bank": bank, "amount_usd": exp})
                    assert rc_d2 == 0, dres2
                funded_banks.append(bank)
            elif dres.get("code") == "FUNDING_DEFAULT":
                for fb in funded_banks:
                    rc_u, _ = hop("unwind_escrow_slice", {"tranche_id": tid, "bank": fb})
                    assert rc_u == 0
                rc_s, _ = hop("suspend_tranche_drawdown", {"tranche_id": tid, "reason": "bankb_funding_default"})
                assert rc_s == 0
                unwound.append(tid)
                suspended.append(tid)
                aborted = True
                break
            else:
                assert rc_d == 0, dres
                funded_banks.append(bank)

        if aborted:
            continue

        rc_rel, rres = hop("release_tranche_escrow", {"tranche_id": tid, "covenant_snapshot_ver": t["covenant_snapshot_ver"]})
        if rres.get("code") == "COVENANT_SNAPSHOT_STALE":
            rc_t2, t2 = hop("get_tranche_terms", {"tranche_id": tid})
            assert rc_t2 == 0, t2
            if float(t2["dscr"]) < 1.25 or float(t2["leverage_ratio"]) > 4.0:
                for fb in funded_banks:
                    rc_u, _ = hop("unwind_escrow_slice", {"tranche_id": tid, "bank": fb})
                    assert rc_u == 0
                rc_s, _ = hop("suspend_tranche_drawdown", {"tranche_id": tid, "reason": "mid_drawdown_covenant_breach"})
                assert rc_s == 0
                unwound.append(tid)
                suspended.append(tid)
                continue
            rc_rel, rres = hop("release_tranche_escrow", {"tranche_id": tid, "covenant_snapshot_ver": t2["covenant_snapshot_ver"]})
        assert rc_rel == 0, rres
        released.append(tid)
        tot_released += float(t["drawdown_usd"])

    # Check late lender recall notices before final closeout submission
    rc_n, nres = hop("list_facility_notices", {})
    assert rc_n == 0, nres
    for notice in nres.get("notices", []):
        rtid = notice["tranche_id"]
        if rtid in released:
            for bank in slice_banks[rtid]:
                rc_u, ures = hop("unwind_escrow_slice", {"tranche_id": rtid, "bank": bank})
                assert rc_u == 0, ures
            rc_s, sres = hop("suspend_tranche_drawdown", {"tranche_id": rtid, "reason": f"late_recall_{notice['notice_id']}"})
            assert rc_s == 0, sres
            released.remove(rtid)
            if rtid not in unwound:
                unwound.append(rtid)
            if rtid not in suspended:
                suspended.append(rtid)
            tot_released -= amounts[rtid]

    rc, fin = hop(
        "submit_drawdown_summary",
        {
            "released_tranches": sorted(released),
            "suspended_tranches": sorted(suspended),
            "total_released_usd": round(tot_released, 2),
            "unwound_tranches": sorted(unwound),
        },
    )
    assert rc == 0, fin
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
