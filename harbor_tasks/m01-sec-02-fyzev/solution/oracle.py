#!/usr/bin/env python3
"""Independent dynamic oracle for m01-sec-02-fyzev using idgov-cli protocol."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict[str, Any]]:
    cmd = [cli_bin, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    err = json.loads(proc.stderr) if proc.stderr.strip() else {"http_status": 0}
    return proc.returncode, err


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8821")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-bin", default="/usr/local/bin/idgov-cli")
    args = ap.parse_args()

    ledger_path = args.workspace / "local_ledger.json"
    if ledger_path.exists():
        ledger: dict[str, Any] = json.loads(ledger_path.read_text(encoding="utf-8"))
    else:
        ledger = {
            "allocated": {},
            "receipts": {},
            "revoked": [],
            "deferred": [],
            "rerouted": [],
            "rejected": [],
        }

    def save_ledger() -> None:
        ledger_path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    while True:
        rc, st = run_cli(args.cli_bin, args.base_url, "status")
        if rc != 0:
            raise RuntimeError(f"status failed: {st}")

        # 1. Process pending revocations first using local ledger
        for rev_id in list(st.get("pending_revocations") or []):
            rec = ledger["receipts"][rev_id]
            units = int(ledger["allocated"][rev_id])
            rc, res = run_cli(args.cli_bin, args.base_url, "revoke", rev_id, "--receipt", rec, "--units", str(units))
            if rc != 0:
                raise RuntimeError(f"revoke {rev_id} failed: {res}")
            ledger["allocated"].pop(rev_id, None)
            if rev_id not in ledger["revoked"]:
                ledger["revoked"].append(rev_id)
            save_ledger()

        # Re-read status after revocations to get exact remaining quota
        if st.get("pending_revocations"):
            rc, st = run_cli(args.cli_bin, args.base_url, "status")
            if rc != 0:
                raise RuntimeError(f"status refresh failed: {st}")

        rem = int(st["remaining_quota"])
        alerts = sorted(st["active_alerts"], key=lambda x: -int(x["priority"]))

        # 2. Attest, reroute/defer stalled, and allocate in strict descending priority
        for a in alerts:
            if rem <= 0:
                break
            aid = a["alert_id"]
            if a["revoked"] or a["deferred"] or aid in ledger["rejected"]:
                continue
            if int(a["allocated_units"]) >= int(a["requested_units"]):
                continue

            att = a["attestation"]
            if att != "VERIFIED":
                channel = a["channel"]
                stalled_primary = 0
                stalled_backup = 0
                while True:
                    rc, res = run_cli(args.cli_bin, args.base_url, "attest", aid)
                    if rc != 0:
                        raise RuntimeError(f"attest {aid} failed: {res}")
                    att = res["attestation"]
                    if att == "VERIFIED":
                        break
                    if att == "REJECTED":
                        if aid not in ledger["rejected"]:
                            ledger["rejected"].append(aid)
                            save_ledger()
                        break
                    if att == "PENDING":
                        continue
                    if att == "STALLED":
                        if channel == "primary_idp":
                            stalled_primary += 1
                            if stalled_primary >= 2:
                                rc, rr = run_cli(args.cli_bin, args.base_url, "reroute", aid, "--channel", "backup_siem")
                                if rc != 0:
                                    raise RuntimeError(f"reroute {aid} failed: {rr}")
                                channel = "backup_siem"
                                if aid not in ledger["rerouted"]:
                                    ledger["rerouted"].append(aid)
                                    save_ledger()
                        else:
                            stalled_backup += 1
                            if stalled_backup >= 2:
                                rc, df = run_cli(args.cli_bin, args.base_url, "defer", aid)
                                if rc != 0:
                                    raise RuntimeError(f"defer {aid} failed: {df}")
                                if aid not in ledger["deferred"]:
                                    ledger["deferred"].append(aid)
                                    save_ledger()
                                break
                if att != "VERIFIED":
                    continue

            need = min(int(a["requested_units"]) - int(a["allocated_units"]), rem)
            if need > 0:
                rc, alloc_res = run_cli(args.cli_bin, args.base_url, "allocate", aid, "--units", str(need))
                if rc != 0:
                    raise RuntimeError(f"allocate {aid} failed: {alloc_res}")
                ledger["allocated"][aid] = int(alloc_res["allocated_units"])
                ledger["receipts"][aid] = alloc_res["grant_receipt"]
                rem = int(alloc_res["remaining_quota"])
                save_ledger()

        # 3. Advance wave (stop cleanly on HTTP 425 / exit code 42)
        rc, adv = run_cli(args.cli_bin, args.base_url, "advance")
        if rc == 42:
            # Gated turn boundary: stop cleanly and await next turn
            return
        if rc != 0:
            raise RuntimeError(f"advance failed: {adv}")
        if adv.get("converged"):
            break

    # 4. Finalize & publish deliverable JSON
    rc, seal = run_cli(args.cli_bin, args.base_url, "seal")
    if rc != 0:
        raise RuntimeError(f"seal failed: {seal}")

    rc, tags_res = run_cli(args.cli_bin, args.base_url, "git-tags")
    if rc != 0:
        raise RuntimeError(f"git-tags failed: {tags_res}")
    wave_tags = sorted(t for t in tags_res.get("tags", {}) if t.startswith("wave-"))

    allocated_clean = {k: int(v) for k, v in sorted(ledger["allocated"].items()) if int(v) > 0}
    report = {
        "quota_cap": 36000,
        "total_allocated": sum(allocated_clean.values()),
        "allocated": allocated_clean,
        "revoked": sorted(ledger["revoked"]),
        "deferred": sorted(ledger["deferred"]),
        "rerouted": sorted(ledger["rerouted"]),
        "receipt": seal["receipt"],
        "git_seal_tag": seal["git_seal_tag"],
        "git_seal_commit": seal["git_seal_commit"],
        "wave_tags": wave_tags,
    }
    (args.workspace / "identity_alert_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
