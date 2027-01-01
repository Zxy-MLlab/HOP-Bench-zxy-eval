#!/usr/bin/env python3
"""Reference oracle for m06-fin-17-fyzev (Municipal Bond Coupon Distribution 2PC Clearing)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
CLI = os.environ.get("MUNI_2PC_CLI", "muni-2pc")


def _parse_json_output(raw: str) -> dict:
    for ln in reversed(raw.splitlines()):
        ln = ln.strip()
        if ln.startswith("{") and ln.endswith("}"):
            return json.loads(ln)
    return {}


def cli(*args: str) -> tuple[int, dict, str]:
    p = subprocess.run([CLI, *args], capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, _parse_json_output(raw), p.stderr


def main() -> None:
    rc, lots_data, _ = cli("list-lots")
    assert rc == 0, lots_data
    rc, _escrow, _ = cli("escrow-status")
    assert rc == 0, _escrow

    # Proactively inspect custody locks and release only expired locks (expires_at <= server_now)
    rc, locks_data, _ = cli("locks")
    assert rc == 0, locks_data
    server_now = int(locks_data["server_now"])
    for lk in locks_data.get("locks", []):
        if lk["state"] == "HELD" and int(lk["expires_at"]) <= server_now:
            rc_rel, rel_body, _ = cli("release-lock", lk["lot_id"])
            assert rc_rel == 0, rel_body

    lots = lots_data["lots"]
    matured = sorted(lt["lot_id"] for lt in lots if lt["status"] != "ACTIVE")
    wires: dict[str, str] = {}

    for lt in lots:
        if lt["status"] != "ACTIVE":
            continue
        lid = lt["lot_id"]
        rc, ear, _ = cli("earmark", lid)
        assert rc == 0, ear

        ver = int(lt.get("version", 1))
        rc, dis, _ = cli("disburse", lid, "--version", str(ver))
        if rc == 0:
            wires[lid] = dis["wire_ref"]
        elif rc == 49 and dis.get("error") == "stale_lot_version":
            rc_r, fresh, _ = cli("list-lots")
            assert rc_r == 0, fresh
            new_ver = next(int(x["version"]) for x in fresh["lots"] if x["lot_id"] == lid)
            rc2, dis2, _ = cli("disburse", lid, "--version", str(new_ver))
            assert rc2 == 0, dis2
            wires[lid] = dis2["wire_ref"]
        elif rc in (53, 54):
            # Reconcile authoritative paid-ledger first before deciding whether to retry
            rc_p, paid, _ = cli("paid-ledger")
            assert rc_p == 0, paid
            by_id = {x["lot_id"]: x["wire_ref"] for x in paid["paid"]}
            if lid in by_id:
                wires[lid] = by_id[lid]
            else:
                rc2, dis2, _ = cli("disburse", lid, "--version", str(ver))
                assert rc2 == 0, dis2
                wires[lid] = dis2["wire_ref"]
        else:
            raise RuntimeError(f"Unexpected exit {rc}: {dis}")

    rc, closed, _ = cli("close-clearing")
    assert rc == 0, closed

    out = {
        "task_id": "m06-fin-17-fyzev",
        "clearing_cycle": lots_data["clearing_cycle"],
        "disbursed_lots": sorted(wires.keys()),
        "matured_excluded_lots": matured,
        "wire_refs": {k: wires[k] for k in sorted(wires)},
        "total_coupon_cents": closed["total_coupon_cents"],
        "dtc_seal": closed["dtc_seal"],
    }
    (WORKSPACE / "muni_coupon_clearing.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
