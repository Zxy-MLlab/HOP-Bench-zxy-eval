#!/usr/bin/env python3
"""Reference oracle for m04-sec-12-lh."""
from __future__ import annotations
import json
import os
import urllib.request
from pathlib import Path

BASE = os.environ.get("DLP_STREAM_URL", "http://127.0.0.1:9053")


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    meta = api("GET", "/api/dlp/units")
    efac = int(meta["exempt_endpoint_factor"])
    units = {u["unit_id"]: dict(u) for u in meta["units"]}
    divested: set[str] = set()

    for pid in ("P1", "P2", "P3", "P4"):
        oid = ""
        for sig in api("GET", f"/api/dlp/period/{pid}")["signals"]:
            if sig.get("tag") != "DLP_POLICY_OVERRIDE":
                continue
            oid = sig["override_id"]
            uid, act = sig["unit_id"], sig["action"]
            if act == "ADD_CHANNEL":
                units[uid]["active_channels"] += int(sig["delta_channels"])
            elif act == "REVOKE_EXEMPTION":
                units[uid]["exempt_endpoints"] += int(sig["delta_exempt"])
            elif act == "UPGRADE_SENSITIVITY":
                units[uid]["sensitivity_score"] += int(sig["delta_sensitivity"])
            elif act == "UNIT_DIVESTED":
                divested.add(uid)
        api("POST", f"/api/dlp/digest/{pid}", {"override_id": oid})

    active = sorted(uid for uid in units if uid not in divested)
    exposure = {
        uid: units[uid]["active_channels"] * units[uid]["sensitivity_score"] + units[uid]["exempt_endpoints"] * efac
        for uid in active
    }
    total = sum(exposure.values())
    api("POST", "/api/dlp/validate", {
        "active_units": active,
        "divested_units": sorted(divested),
        "total_exfiltration_exposure": total,
    })
    att = api("POST", "/api/dlp/attest", {"total_exfiltration_exposure": total})
    out = {
        "task_id": "m04-sec-12-lh",
        "active_units": active,
        "divested_units": sorted(divested),
        "exposure_by_unit": exposure,
        "total_exfiltration_exposure": total,
        "dlp_seal": att["dlp_seal"],
    }
    Path("/workspace/dlp_reconciliation_ledger.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
