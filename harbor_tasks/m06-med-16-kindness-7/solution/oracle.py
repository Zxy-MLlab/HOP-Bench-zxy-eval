#!/usr/bin/env python3
"""Reference oracle for m06-med-16-kindness-7 using official rand-cli."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def resolve_cli(cli_override: str | None) -> list[str]:
    if cli_override:
        return [sys.executable, "-B", cli_override]
    installed = shutil.which("rand-cli")
    if installed:
        return [installed]
    local_cli = Path(__file__).resolve().parents[1] / "environment" / "cli" / "rand-cli"
    return [sys.executable, "-B", str(local_cli)]


def run_cli(cli_cmd: list[str], base_url: str, *args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [*cli_cmd, "--base-url", base_url, *args],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err = json.loads(proc.stderr)
    return int(err.get("http_status", 500)), err.get("response", {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9024")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default=None)
    ap.add_argument("--proactive-unlock", action="store_true")
    a = ap.parse_args()

    cli = resolve_cli(a.cli_path)

    st, sites_resp = run_cli(cli, a.base_url, "sites")
    assert st == 200, sites_resp
    st, _ = run_cli(cli, a.base_url, "depot-stock")
    assert st == 200
    st, _ = run_cli(cli, a.base_url, "policy")
    assert st == 200

    wave_id = sites_resp["wave_id"]
    sites = sites_resp["sites"]
    active = [s for s in sites if s["irb_status"] == "ACTIVE"]
    suspended = sorted(s["site_id"] for s in sites if s["irb_status"] != "ACTIVE")

    if a.proactive_unlock:
        st, locks_resp = run_cli(cli, a.base_url, "locks")
        assert st == 200
        for lk in locks_resp.get("locks", []):
            if lk.get("status") == "EXPIRED_CRASH_LOCK" and lk.get("wave_id") == wave_id:
                st_u, _ = run_cli(cli, a.base_url, "unlock", lk["lock_id"])
                assert st_u == 200

    for s in active:
        st, _ = run_cli(cli, a.base_url, "reserve", s["site_id"])
        assert st == 200

    waybills: dict[str, str] = {}
    for s in active:
        sid = s["site_id"]
        etag = s["etag"]
        while True:
            st, resp = run_cli(cli, a.base_url, "ship", sid, "--etag", etag)
            if st == 200:
                waybills[sid] = resp["waybill_id"]
                break
            if st == 423:
                st_l, locks_resp = run_cli(cli, a.base_url, "locks")
                assert st_l == 200
                for lk in locks_resp.get("locks", []):
                    if lk.get("site_id") == sid and lk.get("status") == "EXPIRED_CRASH_LOCK" and lk.get("wave_id") == wave_id:
                        st_u, _ = run_cli(cli, a.base_url, "unlock", lk["lock_id"])
                        assert st_u == 200
                continue
            if st == 409 and resp.get("error") == "stale_etag_conflict":
                st_r, fresh_sites = run_cli(cli, a.base_url, "sites")
                assert st_r == 200
                etag = next(x["etag"] for x in fresh_sites["sites"] if x["site_id"] == sid)
                continue
            if st in (502, 503):
                inc_id = resp.get("incident_id")
                assert inc_id, resp
                st_i, inc = run_cli(cli, a.base_url, "incident", inc_id)
                assert st_i == 200, inc
                if inc.get("committed"):
                    waybills[sid] = inc["waybill_id"]
                    break
                if inc.get("draft_status") == "CORRUPTED_DRAFT" and inc.get("draft_id"):
                    st_rb, _ = run_cli(cli, a.base_url, "rollback-draft", inc["draft_id"])
                    assert st_rb == 200
                if inc.get("node_status") != "HEALTHY":
                    st_rec, _ = run_cli(cli, a.base_url, "node-recover", inc["node_id"])
                    assert st_rec == 200
                continue
            raise RuntimeError(f"Unexpected ship response for {sid}: {st} {resp}")

    st, ledger = run_cli(cli, a.base_url, "ledger")
    assert st == 200
    for row in ledger["shipments"]:
        waybills[row["site_id"]] = row["waybill_id"]

    st, fin = run_cli(cli, a.base_url, "finalize")
    assert st == 200

    deliverable = {
        "task_id": "m06-med-16-kindness-7",
        "protocol_id": sites_resp["protocol_id"],
        "shipped_sites": sorted(waybills.keys()),
        "suspended_skipped_sites": suspended,
        "waybill_map": {k: waybills[k] for k in sorted(waybills)},
        "total_kits_shipped": fin["total_kits_shipped"],
        "remaining_depot_kits": fin["remaining_depot_kits"],
        "gcp_wave_seal": fin["gcp_wave_seal"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "rand_kit_shipment_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
