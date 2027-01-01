#!/usr/bin/env python3
"""Reference oracle solution for m06-fin-05-felix-robot via official synd-cli."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from typing import Any


def run_cli(*argv: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(["synd-cli", *argv], capture_output=True, text=True, check=False)
    raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    if proc.returncode != 0:
        lines = raw.splitlines()
        if lines and lines[0].startswith("HTTP "):
            raw = "\n".join(lines[1:]).strip()
    payload = json.loads(raw) if raw else {}
    return proc.returncode, payload


def calc_settlement(tranche: dict[str, Any]) -> dict[str, float]:
    drawdown = float(tranche["drawdown_usd"])
    fee_bps = int(tranche["arrangement_fee_bps"])
    shares = tranche["syndicate_shares"]
    fee = round(drawdown * fee_bps / 10000.0, 2)
    net = round(drawdown - fee, 2)
    ba = round(net * float(shares["BankA"]), 2)
    bb = round(net * float(shares["BankB"]), 2)
    bc = round(net - ba - bb, 2)
    return {"fee": fee, "net": net, "a": ba, "b": bb, "c": bc}


def compliant(tranche: dict[str, Any]) -> bool:
    return (
        (not bool(tranche["restricted_flag"]))
        and float(tranche["dscr"]) >= 1.25
        and float(tranche["leverage_ratio"]) <= 4.00
    )


def solve(reactive_lock: bool = False) -> int:
    rc, roster = run_cli("roster")
    assert rc == 0, roster

    rc_l, lock_resp = run_cli("locks")
    assert rc_l == 0, lock_resp
    active_lock_tids: set[str] = set()
    expired_locks: dict[str, str] = {}
    for lk in lock_resp.get("locks", []):
        if lk.get("expired"):
            expired_locks[lk["tranche_id"]] = lk["lock_id"]
        else:
            active_lock_tids.add(lk["tranche_id"])

    if not reactive_lock:
        for tid, lock_id in sorted(expired_locks.items()):
            rc_u, ures = run_cli("unlock", tid, "--lock-id", lock_id)
            assert rc_u == 0, ures

    for tr in roster["tranches"]:
        tid = tr["tranche_id"]
        if tid in active_lock_tids:
            continue

        if not compliant(tr):
            rc_s, sres = run_cli("suspend", tid, "--if-match", tr["etag"], "--reason", "covenant_or_restricted")
            assert rc_s == 0, sres
            continue

        cur = tr
        for _ in range(3):
            figs = calc_settlement(cur)
            rc_c, cres = run_cli(
                "commit",
                tid,
                "--if-match",
                cur["etag"],
                "--net-usd",
                f"{figs['net']:.2f}",
                "--bank-a",
                f"{figs['a']:.2f}",
                "--bank-b",
                f"{figs['b']:.2f}",
                "--bank-c",
                f"{figs['c']:.2f}",
            )
            if rc_c == 0:
                break

            code = cres.get("code")
            if code == "TRANCHE_LOCKED":
                rc_l2, lk2 = run_cli("locks")
                assert rc_l2 == 0, lk2
                match_lk = next((x for x in lk2.get("locks", []) if x["tranche_id"] == tid), None)
                assert match_lk is not None and match_lk["expired"], match_lk
                rc_u, ures = run_cli("unlock", tid, "--lock-id", match_lk["lock_id"])
                assert rc_u == 0, ures
                continue

            if code == "ETAG_CONFLICT":
                rc_g, fresh = run_cli("tranche", tid)
                assert rc_g == 0, fresh
                cur = fresh
                if not compliant(cur):
                    rc_s, sres = run_cli("suspend", tid, "--if-match", cur["etag"], "--reason", "covenant_breach_v2")
                    assert rc_s == 0, sres
                    break
                continue

            if code in ("UPSTREAM_UNAVAILABLE", "GATEWAY_TIMEOUT"):
                rc_i, inc = run_cli("incident", tid)
                assert rc_i == 0, inc
                if inc.get("ledger_status") == "committed":
                    break
                rc_g, fresh = run_cli("tranche", tid)
                assert rc_g == 0, fresh
                cur = fresh
                continue

            raise RuntimeError(f"Unexpected commit error on {tid}: {cres}")

    rc_r, rec = run_cli("reconcile")
    assert rc_r == 0, rec

    summary = {
        "facility_window": rec["facility_window"],
        "committed_tranches": sorted(rec["committed_tranches"]),
        "suspended_tranches": sorted(rec["suspended_tranches"]),
        "deferred_tranches": sorted(rec["deferred_tranches"]),
        "total_net_disbursement_usd": round(float(rec["total_net_disbursement_usd"]), 2),
        "total_fee_usd": round(float(rec["total_fee_usd"]), 2),
        "bank_totals_usd": {
            "BankA": round(float(rec["bank_totals_usd"]["BankA"]), 2),
            "BankB": round(float(rec["bank_totals_usd"]["BankB"]), 2),
            "BankC": round(float(rec["bank_totals_usd"]["BankC"]), 2),
        },
    }
    out_path = Path(os.environ.get("SYND_CLOSEOUT_OUT", "/workspace/output/closeout_summary.json"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    rc_cl, clres = run_cli("closeout", "--file", str(out_path))
    assert rc_cl == 0, clres
    return 0


if __name__ == "__main__":
    raise SystemExit(solve())
