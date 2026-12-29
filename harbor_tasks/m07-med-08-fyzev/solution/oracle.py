#!/usr/bin/env python3
"""Reference oracle for m07-med-08-fyzev."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8991")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    sites = call(args.base_url, "GET", "/api/trial/sites")["sites"]
    edc = call(args.base_url, "GET", "/api/trial/edc/saes")["edc_saes"]
    safety = call(args.base_url, "GET", "/api/trial/safety/saes")["safety_saes"]
    criteria = call(args.base_url, "GET", "/api/trial/dsmb/criteria")

    max_uncoded = int(criteria["max_uncoded_saes"])
    lock_ready = []
    held = {}
    for s in sites:
        sid = s["site_id"]
        e_rec = edc[sid]
        s_rec = safety[sid]
        if criteria["require_pi_signoff"] and not s["pi_signed_off"]:
            held[sid] = "MISSING_PI_SIGNOFF"
            continue
        if int(e_rec["uncoded_sae_count"]) > max_uncoded:
            held[sid] = "UNCODED_MEDDRA_SAE"
            continue
        if criteria["require_edc_safety_parity"] and int(e_rec["edc_sae_count"]) != int(s_rec["safety_db_sae_count"]):
            held[sid] = "EDC_SAFETY_MISMATCH"
            continue
        lock_ready.append({"site_id": sid, "reconciled_sae_count": int(e_rec["edc_sae_count"])})

    call(
        args.base_url,
        "POST",
        "/api/trial/reconcile/submit",
        {"lock_ready_sites": lock_ready, "held_sites": held},
    )
    st = call(args.base_url, "GET", "/api/trial/dsmb/status")
    assert st["staged"] is True

    rb1 = call(args.base_url, "GET", "/api/trial/dsmb/readback")
    amended = []
    for entry in rb1["sites"]:
        if entry["status"] != "RECONCILED":
            call(
                args.base_url,
                "POST",
                "/api/trial/reconcile/amend",
                {
                    "site_id": entry["site_id"],
                    "reconciled_sae_count": entry["live_safety_sae_count"],
                    "delayed_sae_id": entry["delayed_sae_id"],
                },
            )
            amended.append(entry["site_id"])

    rb2 = call(args.base_url, "GET", "/api/trial/dsmb/readback")
    assert rb2["clean"] is True and rb2["discrepancy_count"] == 0

    lock = call(args.base_url, "POST", "/api/trial/lock", {})
    dossier = {
        "task_id": "m07-med-08-fyzev",
        "locked_sites": sorted(r["site_id"] for r in lock_ready),
        "held_sites": {k: held[k] for k in sorted(held)},
        "amended_sites": sorted(amended),
        "total_locked_saes": lock["total_locked_saes"],
        "dsmb_readback_clean": lock["dsmb_readback_clean"],
        "database_lock_seal": lock["database_lock_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "dsmb_ae_lock_dossier.json").write_text(
        json.dumps(dossier, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
