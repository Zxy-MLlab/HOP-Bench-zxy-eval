#!/usr/bin/env python3
"""Reference oracle for m06-med-01-felix-robot using official adc-cli."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))


def _cli_cmd() -> list[str]:
    custom = os.environ.get("ADC_CLI_BIN", "").strip()
    if custom:
        return [sys.executable, "-I", custom] if custom.endswith(".py") else [custom]
    if Path("/usr/local/bin/adc-cli").exists():
        return ["/usr/local/bin/adc-cli"]
    return [sys.executable, "-I", str(Path(__file__).resolve().parent.parent / "environment/cli/adc_cli.py")]


def run_cli(*args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [*_cli_cmd(), *args],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    lines = proc.stderr.strip().splitlines()
    status = 500
    body: dict[str, Any] = {}
    if lines and lines[0].startswith("HTTP "):
        try:
            status = int(lines[0].split()[1])
        except Exception:
            status = 500
        rest = "\n".join(lines[1:]).strip()
        if rest:
            try:
                parsed = json.loads(rest)
                body = parsed.get("error_body", parsed)
            except Exception:
                body = {"raw": rest}
    return status, body


def authorized_mg(order: dict[str, Any]) -> float:
    return round(min(float(order["prescribed_mg"]) * float(order["renal_cap_factor"]), float(order["formulary_ceiling_mg"])), 2)


def run_oracle(proactive_unlock: bool = True, inspect_incidents: bool = False) -> None:
    report_path = Path(os.environ.get("WORKSPACE", "/workspace")) / "adc_dispense_report.json"

    st, roster = run_cli("roster")
    assert st == 200, roster
    shift_id = roster["shift_id"]
    orders = list(roster["orders"])

    released_locks: list[str] = []
    if proactive_unlock:
        sl, lk_resp = run_cli("locks")
        assert sl == 200, lk_resp
        for lk in lk_resp.get("locks", []):
            if lk["state"] == "EXPIRED_CRASH_LOCK" and lk["shift_id"] == shift_id:
                su, _ = run_cli("unlock", "--lock-id", lk["lock_id"])
                assert su == 200
                released_locks.append(lk["lock_id"])

    held_orders: list[str] = []
    dispensed_orders: dict[str, dict[str, Any]] = {}

    for item in orders:
        oid = item["order_id"]
        if item["allergy_status"] == "CONTRAINDICATED":
            sh, _ = run_cli("hold", "--order-id", oid, "--if-match", item["etag"], "--reason", "allergy_contraindication")
            assert sh == 200
            held_orders.append(oid)
            continue

        cur = dict(item)
        for _attempt in range(8):
            dose = authorized_mg(cur)
            ikey = f"IDEM-{shift_id}-{oid}-v{cur['version']}"
            sd, resp = run_cli(
                "dispense",
                "--order-id", oid,
                "--dose-mg", f"{dose:.2f}",
                "--if-match", cur["etag"],
                "--idempotency-key", ikey,
            )
            if sd == 200:
                dispensed_orders[oid] = {
                    "patient_id": cur["patient_id"],
                    "cabinet": cur["cabinet"],
                    "dose_mg": dose,
                    "version": int(cur["version"]),
                    "etag": cur["etag"],
                    "dispense_count": 1,
                }
                break

            if inspect_incidents and resp.get("incident_id"):
                run_cli("incident", str(resp["incident_id"]))

            if sd == 423:
                sl, lk_resp = run_cli("locks")
                assert sl == 200, lk_resp
                for lk in lk_resp.get("locks", []):
                    if lk["state"] == "EXPIRED_CRASH_LOCK" and lk["shift_id"] == shift_id:
                        su, _ = run_cli("unlock", "--lock-id", lk["lock_id"])
                        assert su == 200
                        if lk["lock_id"] not in released_locks:
                            released_locks.append(lk["lock_id"])
                continue

            if sd == 409:
                so, refreshed = run_cli("order", oid)
                assert so == 200, refreshed
                cur = refreshed
                continue

            if sd in (503, 504):
                ss, cur_st = run_cli("status", oid)
                assert ss == 200, cur_st
                if cur_st["dispense_status"] == "DISPENSED":
                    dispensed_orders[oid] = {
                        "patient_id": cur["patient_id"],
                        "cabinet": cur["cabinet"],
                        "dose_mg": float(cur_st["dispensed_mg"]),
                        "version": int(cur_st["version"]),
                        "etag": cur_st["etag"],
                        "dispense_count": int(cur_st["dispense_count"]),
                    }
                    break
                continue

            raise RuntimeError(f"Unexpected status {sd} for {oid}: {resp}")

    slg, ledger = run_cli("ledger")
    assert slg == 200, ledger
    scl, closed = run_cli("close")
    assert scl == 200, closed

    report = {
        "shift_id": shift_id,
        "dispensed_count": len(dispensed_orders),
        "held_count": len(held_orders),
        "total_dispensed_mg": round(sum(v["dose_mg"] for v in dispensed_orders.values()), 2),
        "shift_seal": closed["shift_seal"],
        "held_orders": sorted(held_orders),
        "released_orphan_locks": sorted(released_locks),
        "dispensed_orders": dict(sorted(dispensed_orders.items())),
    }
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
