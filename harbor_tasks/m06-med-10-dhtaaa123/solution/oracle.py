#!/usr/bin/env python3
"""Reference oracle solution for m06-med-10-dhtaaa123 using official rx-cli."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BATCH_ID = "RX-BATCH-2026-S19"
TASK_ID = "m06-med-10-dhtaaa123"
CLI = os.environ.get("RX_CLI_BIN", "rx-cli")


def run_cli(*args: str) -> tuple[int, dict, str]:
    cmd = [CLI, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout), proc.stderr
    # Parse "[RX-CLI FAULT] HTTP <status> <code>: <json>"
    err = proc.stderr.strip()
    status = 500
    payload: dict = {"raw": err}
    if "HTTP " in err:
        try:
            after = err.split("HTTP ", 1)[1]
            status = int(after.split(" ", 1)[0])
            if ": " in after:
                payload = json.loads(after.split(": ", 1)[1])
        except Exception:
            pass
    return status, payload, err


def is_contraindicated(order: dict) -> bool:
    return (
        order.get("status") == "CONTRAINDICATED_HOLD"
        or bool(order.get("drug_allergy_conflict"))
        or order.get("interaction_grade") == "CONTRAINDICATED"
    )


def calc_dose(order: dict) -> tuple[int, int]:
    raw = int(order["patient_weight_kg"]) * int(order["dose_mg_per_kg"]) * int(order["doses_per_day"])
    thr = int(order["renal_threshold_egfr"])
    adj = (raw // 2) if (thr > 0 and int(order["egfr_ml_min"]) < thr) else raw
    daily_mg = min(adj, int(order["max_daily_mg"]))
    u_mg = int(order["dispense_unit_mg"])
    units = (daily_mg + u_mg - 1) // u_mg
    return daily_mg, units


def main() -> None:
    st, ord_resp, _ = run_cli("orders")
    assert st == 200, ord_resp
    orders = ord_resp["orders"]

    st, _, _ = run_cli("vault")
    assert st == 200
    st, _, _ = run_cli("alerts")
    assert st == 200

    excluded: list[str] = []
    rx_versions: dict[str, int] = {}
    rx_daily_mg: dict[str, int] = {}
    rx_units: dict[str, int] = {}
    receipts: dict[str, str] = {}

    for order in orders:
        rx_id = order["rx_id"]
        if is_contraindicated(order):
            excluded.append(rx_id)
            continue

        cur = order
        while True:
            ver = int(cur["order_version"])
            etag = cur["order_etag"]
            daily_mg, units = calc_dose(cur)
            idem = f"DISP-{BATCH_ID}-{rx_id}-v{ver}"

            st, v_resp, _ = run_cli(
                "verify", rx_id,
                "--version", str(ver),
                "--etag", etag,
                "--daily-mg", str(daily_mg),
                "--units", str(units),
            )
            if st == 409:
                run_cli("incident", rx_id)
                st_r, r_resp, _ = run_cli("order", rx_id)
                assert st_r == 200, r_resp
                cur = r_resp["order"]
                continue
            assert st == 200, (rx_id, st, v_resp)
            token = v_resp["verification_token"]

            rebased = False
            while True:
                st, d_resp, _ = run_cli(
                    "dispense", rx_id,
                    "--token", token,
                    "--version", str(ver),
                    "--etag", etag,
                    "--daily-mg", str(daily_mg),
                    "--units", str(units),
                    "--idempotency-key", idem,
                )
                if st == 200:
                    rx_versions[rx_id] = ver
                    rx_daily_mg[rx_id] = daily_mg
                    rx_units[rx_id] = units
                    receipts[rx_id] = d_resp["dispense_receipt"]
                    break
                if st == 409:
                    run_cli("incident", rx_id)
                    st_r, r_resp, _ = run_cli("order", rx_id)
                    assert st_r == 200, r_resp
                    cur = r_resp["order"]
                    rebased = True
                    break
                if st == 504:
                    run_cli("incident", rx_id)
                    st_s, s_resp, _ = run_cli("status", rx_id)
                    assert st_s == 200, s_resp
                    assert s_resp["dispense_state"] == "DISPENSED", s_resp
                    rx_versions[rx_id] = int(s_resp["order_version"])
                    rx_daily_mg[rx_id] = int(s_resp["daily_mg"])
                    rx_units[rx_id] = int(s_resp["units"])
                    receipts[rx_id] = s_resp["dispense_receipt"]
                    break
                if st == 423:
                    run_cli("incident", rx_id)
                    st_l, l_resp, _ = run_cli("locks")
                    assert st_l == 200, l_resp
                    for lk in l_resp["locks"]:
                        if (
                            lk["rx_id"] == rx_id
                            and lk["batch_id"] == BATCH_ID
                            and lk["lock_state"] == "EXPIRED_CRASH_LOCK"
                        ):
                            st_u, u_resp, _ = run_cli("unlock", lk["lock_id"])
                            assert st_u == 200, u_resp
                    continue
                if st == 503:
                    run_cli("incident", rx_id)
                    continue
                raise RuntimeError(f"Unexpected fault on {rx_id}: HTTP {st} {d_resp}")

            if not rebased:
                break

    st, _, _ = run_cli("ledger")
    assert st == 200
    st, seal_resp, _ = run_cli("seal")
    assert st == 200, seal_resp

    manifest = {
        "task_id": TASK_ID,
        "batch_id": BATCH_ID,
        "dispensed_rx": sorted(receipts.keys()),
        "excluded_rx": sorted(excluded),
        "rx_versions": {k: rx_versions[k] for k in sorted(rx_versions)},
        "rx_daily_mg": {k: rx_daily_mg[k] for k in sorted(rx_daily_mg)},
        "rx_units": {k: rx_units[k] for k in sorted(rx_units)},
        "receipts": {k: receipts[k] for k in sorted(receipts)},
        "total_units_dispensed": int(seal_resp["total_units_dispensed"]),
        "total_daily_mg_dispensed": int(seal_resp["total_daily_mg_dispensed"]),
        "shift_seal": seal_resp["shift_seal"],
    }
    out_path = Path(os.environ.get("WORKSPACE_DIR", "/workspace")) / "pharmacy_dispense_manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
