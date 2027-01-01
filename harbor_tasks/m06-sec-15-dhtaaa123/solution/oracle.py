#!/usr/bin/env python3
"""Reference oracle for m06-sec-15-dhtaaa123 (DNSSEC ZSK/DS 2PC Rollover INC-9028)."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def run_cli(cli_cmd: list[str], base_url: str, *args: str) -> tuple[int, dict]:
    cmd = [*cli_cmd, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    lines = proc.stderr.strip().splitlines()
    status = 0
    if lines and lines[0].startswith("HTTP "):
        try:
            status = int(lines[0].split()[1])
        except ValueError:
            status = 0
    body_text = "\n".join(lines[1:]) if len(lines) > 1 else "{}"
    try:
        payload = json.loads(body_text)
    except Exception:
        payload = {"raw": proc.stderr}
    return status, payload


def resolve_cli() -> list[str]:
    if shutil.which("dnssec-ctl"):
        return ["dnssec-ctl"]
    local = Path(__file__).resolve().parents[1] / "environment" / "cli" / "dnssec_ctl.py"
    return [sys.executable, "-B", str(local)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9028")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--proactive-lock", action="store_true", help="Inspect and release expired lock before publishing")
    args = ap.parse_args()

    cli = resolve_cli()
    base = args.base_url

    # 1. Preflight reads
    st, zones_resp = run_cli(cli, base, "zones")
    assert st == 200, zones_resp
    assert run_cli(cli, base, "parent-delegation")[0] == 200
    assert run_cli(cli, base, "ttl-window")[0] == 200
    assert run_cli(cli, base, "ksk-inventory")[0] == 200

    batch = zones_resp["registry_batch"]
    zones = zones_resp["zones"]
    eligible = [z for z in zones if z["rollover_status"] == "ELIGIBLE"]
    locked = sorted(z["zone_id"] for z in zones if z["rollover_status"] != "ELIGIBLE")

    if args.proactive_lock:
        st_l, locks_resp = run_cli(cli, base, "locks")
        assert st_l == 200
        for lk in locks_resp["locks"]:
            if lk["registry_batch"] == batch and lk["lock_state"] == "EXPIRED_CRASH_LOCK" and lk["lease_expired"]:
                st_rl, _ = run_cli(cli, base, "release-lock", "--lock", lk["lock_id"])
                assert st_rl == 200

    # 2. Stage all ELIGIBLE zones
    reservations: dict[str, str] = {}
    etags: dict[str, str] = {z["zone_id"]: z["etag"] for z in eligible}
    for z in eligible:
        zid = z["zone_id"]
        st, resp = run_cli(cli, base, "stage-zsk", "--zone", zid)
        assert st == 200, (zid, st, resp)
        reservations[zid] = resp["reservation_id"]

    # 3. Publish DS records with full M06-D1 fault recovery
    digests: dict[str, str] = {}
    for z in eligible:
        zid = z["zone_id"]
        while True:
            etag = etags[zid]
            res_id = reservations[zid]
            idem = f"IDEM-{batch}-{zid}-{etag}"
            st, resp = run_cli(
                cli,
                base,
                "publish-ds",
                "--zone",
                zid,
                "--etag",
                etag,
                "--reservation",
                res_id,
                "--idem-key",
                idem,
            )
            if st == 200:
                digests[zid] = resp["ds_digest"]
                break
            if st == 423:
                st_l, locks_resp = run_cli(cli, base, "locks")
                assert st_l == 200
                for lk in locks_resp["locks"]:
                    if (
                        lk["zone_id"] == zid
                        and lk["registry_batch"] == batch
                        and lk["lock_state"] == "EXPIRED_CRASH_LOCK"
                        and lk["lease_expired"]
                    ):
                        st_rl, _ = run_cli(cli, base, "release-lock", "--lock", lk["lock_id"])
                        assert st_rl == 200
                continue
            if st == 503:
                st_i, inc = run_cli(cli, base, "incident", zid)
                assert st_i == 200, inc
                if inc["reservation_state"] == "DIRTY_RRSIG_BUFFER":
                    st_rb, _ = run_cli(cli, base, "rollback-zsk", "--reservation", inc["active_reservation_id"])
                    assert st_rb == 200
                    if inc["current_zone_etag"] != etag:
                        st_z, fresh_zones = run_cli(cli, base, "zones")
                        assert st_z == 200
                        etags[zid] = next(x["etag"] for x in fresh_zones["zones"] if x["zone_id"] == zid)
                    st_rs, restaged = run_cli(cli, base, "stage-zsk", "--zone", zid)
                    assert st_rs == 200, restaged
                    reservations[zid] = restaged["reservation_id"]
                continue
            if st == 504:
                st_s, zstat = run_cli(cli, base, "zone-status", zid)
                assert st_s == 200, zstat
                if zstat["ds_published"]:
                    digests[zid] = zstat["ds_digest"]
                    break
                continue
            raise RuntimeError(f"Unhandled publish-ds response for {zid}: HTTP {st} {resp}")

    # 4. Final ledger reconciliation before sealing
    st_led, ledger = run_cli(cli, base, "ds-ledger")
    assert st_led == 200, ledger
    for row in ledger["publications"]:
        digests[row["zone_id"]] = row["ds_digest"]

    # 5. Seal rollover batch
    st_seal, sealed = run_cli(cli, base, "seal-rollover")
    assert st_seal == 200, sealed

    deliverable = {
        "task_id": "m06-sec-15-dhtaaa123",
        "registry_batch": batch,
        "published_zones": sorted(digests.keys()),
        "locked_skipped_zones": locked,
        "ds_digest_map": {k: digests[k] for k in sorted(digests)},
        "total_ds_records_published": sealed["total_ds_records_published"],
        "rollover_attestation": sealed["rollover_attestation"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "dnssec_rollover_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
