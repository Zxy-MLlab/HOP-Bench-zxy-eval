#!/usr/bin/env python3
"""Reference oracle for m07-med-11-lh (Hospital Formulary Narcotic Vault Closeout Verification)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, args: list[str]) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8992")
    ap.add_argument("--cli-path", default="/usr/local/bin/vault-close")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    cli = args.cli_path
    base = args.base_url

    policy = run_cli(cli, base, ["policy"])
    stations_resp = run_cli(cli, base, ["stations"])
    witness_resp = run_cli(cli, base, ["witness-logs"])

    witness_by_station: dict[str, int] = {}
    for w in witness_resp["witness_logs"]:
        sid = w["station_id"]
        witness_by_station[sid] = witness_by_station.get(sid, 0) + int(w["waste_units"])

    audit_items = []
    initial_counts: dict[str, int] = {}
    for st in stations_resp["stations"]:
        sid = st["station_id"]
        pending = witness_by_station.get(sid, 0)
        expected = int(st["opening_units"]) - int(st["dispensed_units"]) - int(st["documented_waste"]) - pending
        variance = int(st["physical_count"]) - expected
        audit_items.append(
            {
                "station_id": sid,
                "expected_closing": expected,
                "pending_waste": pending,
                "variance": variance,
            }
        )
        initial_counts[sid] = int(st["physical_count"])

    run_cli(cli, base, ["audit-discrepancies", "--payload", json.dumps({"stations": audit_items})])
    run_cli(cli, base, ["submit-batch", "--payload", json.dumps({"counts": initial_counts})])

    rb1 = run_cli(cli, base, ["witness-readback"])
    assert rb1["readback_status"] == "MISMATCH", rb1
    flagged = rb1["mismatched_stations"][0]["station_id"]

    delta_resp = run_cli(cli, base, ["adc-delta", "--station", flagged])
    delta = delta_resp["delta"]
    assert delta is not None, delta_resp

    run_cli(
        cli,
        base,
        [
            "amend-station",
            "--station",
            flagged,
            "--adjusted-count",
            str(delta["authoritative_count"]),
            "--delta-id",
            delta["delta_id"],
        ],
    )

    rb2 = run_cli(cli, base, ["witness-readback"])
    assert rb2["readback_status"] == "MATCHED", rb2

    preseal = run_cli(cli, base, ["preseal-check"])
    assert preseal["invariants_passed"] is True, preseal

    seal_digest = preseal["seal_digest"]
    seal_resp = run_cli(cli, base, ["seal", "--seal-digest", seal_digest])
    assert seal_resp["status"] == "SEALED", seal_resp

    deliverable = {
        "policy_id": policy["policy_id"],
        "facility": policy["facility"],
        "audited_stations": len(audit_items),
        "amended_station": flagged,
        "delta_id": delta["delta_id"],
        "readback_verified": True,
        "seal_digest": seal_digest,
        "total_final_units": preseal["total_final_units"],
        "final_counts": preseal["final_counts"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / policy["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
