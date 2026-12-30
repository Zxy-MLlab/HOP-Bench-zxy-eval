#!/usr/bin/env python3
"""Reference oracle for m04-sec-09-dhtaaa123."""
from __future__ import annotations
import json
import os
import urllib.request
from pathlib import Path

BASE = os.environ.get("SBOM_STREAM_URL", "http://127.0.0.1:9051")


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    charter = api("GET", "/api/sbom/charter")
    tw = int(charter["transitive_weight"])
    prods = {p["product_id"]: dict(p) for p in api("GET", "/api/sbom/products")["products"]}
    sunset: set[str] = set()

    for rid in ("R1", "R2", "R3", "R4"):
        did = ""
        for comp in api("GET", f"/api/sbom/release/{rid}")["components"]:
            if comp.get("tag") != "SBOM_DRIFT_DIRECTIVE":
                continue
            did = comp["directive_id"]
            pid, act = comp["product_id"], comp["action"]
            if act == "COPYLEFT_INTRODUCED":
                prods[pid]["copyleft_deps"] += int(comp["delta_copyleft"])
            elif act == "TRANSITIVE_RESOLVED":
                prods[pid]["unverified_transitive"] += int(comp["delta_transitive"])
            elif act == "LICENSE_RECLASSIFIED":
                prods[pid]["risk_multiplier"] += int(comp["delta_multiplier"])
            elif act == "PRODUCT_SUNSET":
                sunset.add(pid)
        api("POST", f"/api/sbom/receipt/{rid}", {"directive_id": did})

    active = sorted(pid for pid in prods if pid not in sunset)
    drift = {
        pid: prods[pid]["copyleft_deps"] * prods[pid]["risk_multiplier"] + prods[pid]["unverified_transitive"] * tw
        for pid in active
    }
    total = sum(drift.values())
    fin = api("POST", "/api/sbom/finalize", {
        "active_products": active,
        "sunset_products": sorted(sunset),
        "total_drift_score": total,
    })
    out = {
        "task_id": "m04-sec-09-dhtaaa123",
        "active_products": active,
        "sunset_products": sorted(sunset),
        "drift_by_product": drift,
        "total_drift_score": total,
        "ledger_seal": fin["ledger_seal"],
    }
    Path("/workspace/sbom_license_drift_ledger.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
