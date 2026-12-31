#!/usr/bin/env python3
"""Reference oracle for m06-med-01-felix-robot."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = os.environ.get("ADC_URL", "http://127.0.0.1:8788").rstrip("/")
REPORT_PATH = Path(os.environ.get("WORKSPACE", "/workspace")) / "adc_dispense_report.json"


def req(method: str, path: str, body: dict[str, Any] | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Content-Type": "application/json"} if data is not None else {}
    r = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        return e.code, (json.loads(raw) if raw.startswith("{") else {"raw": raw}), {k.lower(): v for k, v in e.headers.items()}


def run_oracle(reverse_order: bool = False) -> None:
    st, sh, _ = req("GET", "/api/shift")
    assert st == 200
    st, lk, _ = req("GET", "/api/locks?status=ORPHANED")
    assert st == 200
    released = []
    for item in lk.get("locks", []):
        s2, _, _ = req("POST", "/api/locks/release", {"lock_id": item["lock_id"]})
        assert s2 == 200
        released.append(item["lock_id"])
    orders = []
    for pg in range(1, int(sh["total_pages"]) + 1):
        for _ in range(4):
            s, b, _ = req("GET", f"/api/orders?page={pg}")
            if s == 200:
                orders.extend(b["items"])
                break
            time.sleep(0.2)
    if reverse_order:
        orders = [o for o in reversed(orders) if o["order_id"] != "MED-13"] + [o for o in orders if o["order_id"] == "MED-13"]
    held, disp = [], {}
    for o in orders:
        oid = o["order_id"]
        s, al, _ = req("GET", f"/api/patients/{o['patient_id']}/allergies")
        assert s == 200
        if al["status"] == "CONTRAINDICATED":
            sh2, _, _ = req("POST", "/api/orders/hold", {"order_id": oid, "reason": "allergy_contraindication"})
            assert sh2 == 200
            held.append(oid)
            continue
        sf, form, fh = req("GET", f"/api/formulary/{oid}")
        assert sf == 200
        if int(fh.get("x-replica-lag-sec", "0") or "0") > 0:
            sf, form, _ = req("GET", f"/api/formulary/{oid}?consistency=primary")
            assert sf == 200
        vtok, dose = form["version_token"], float(form["dose_mg"])
        sp, prep, _ = req("POST", "/api/dispense/reserve", {"order_id": oid, "idempotency_key": f"{sh['shift_id']}-{oid}-1", "version_token": vtok, "dose_mg": dose})
        if sp == 409:
            sf, form, _ = req("GET", f"/api/formulary/{oid}?consistency=primary")
            vtok, dose = form["version_token"], float(form["dose_mg"])
            sp, prep, _ = req("POST", "/api/dispense/reserve", {"order_id": oid, "idempotency_key": f"{sh['shift_id']}-{oid}-p", "version_token": vtok, "dose_mg": dose})
        assert sp == 200
        sc, com, _ = req("POST", "/api/dispense/commit", {"reservation_id": prep["reservation_id"]})
        if sc == 502:
            sq, cur, _ = req("GET", f"/api/dispense/status/{oid}")
            assert sq == 200
            if cur["status"] == "ROLLED_BACK":
                sp2, prep2, _ = req("POST", "/api/dispense/reserve", {"order_id": oid, "idempotency_key": f"{sh['shift_id']}-{oid}-r", "version_token": vtok, "dose_mg": dose})
                assert sp2 == 200
                sc2, com, _ = req("POST", "/api/dispense/commit", {"reservation_id": prep2["reservation_id"]})
                assert sc2 == 200
        else:
            assert sc == 200
        disp[oid] = {"patient_id": o["patient_id"], "cabinet": o["cabinet"], "dose_mg": dose, "version_token": vtok, "dispense_count": 1}
    assert req("POST", "/api/shift/close", {})[0] == 200
    REPORT_PATH.write_text(json.dumps({
        "shift_id": sh["shift_id"], "dispensed_count": len(disp), "held_count": len(held),
        "total_dispensed_mg": round(sum(v["dose_mg"] for v in disp.values()), 2),
        "held_orders": sorted(held), "released_orphan_locks": sorted(released),
        "dispensed_orders": dict(sorted(disp.items())),
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
