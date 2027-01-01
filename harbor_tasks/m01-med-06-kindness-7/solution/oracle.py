#!/usr/bin/env python3
"""Reference oracle for m01-med-06-kindness-7 using only chart-scan-cli."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

CLI = os.environ.get("CHART_SCAN_CLI", "/usr/local/bin/chart-scan-cli")
WORKSPACE = Path(os.environ.get("WORKSPACE_DIR", "/workspace"))


def run_cli(*args: str) -> dict[str, Any]:
    proc = subprocess.run(
        [CLI, *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"CLI failed ({proc.returncode}) for {args}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def triage_action_for(batch: dict[str, Any], qc_policy: dict[str, int]) -> str | None:
    reason = str(batch.get("reject_reason") or "")
    min_qc = int(qc_policy[batch["chart_type"]])
    if reason == "MISSING_SIGNATURE":
        return "RETURN_TO_WARD"
    if reason == "DUP_CHART":
        return "VOID_DUPLICATE"
    if reason == "WRONG_DEPT":
        return "CROSS_DEPT_REROUTE"
    if reason == "LOW_DPI" or int(batch["qc_score"]) < min_qc:
        return "QUEUE_RESCAN"
    return None


def compute_wave1_stop_rounds(batches: list[dict[str, Any]], depts: list[str]) -> dict[str, int]:
    stops: dict[str, int] = {}
    for d in depts:
        by_round: dict[int, list[dict[str, Any]]] = {}
        for b in batches:
            if b["dept"] == d:
                by_round.setdefault(int(b["scan_round"]), []).append(b)
        for rnd in sorted(by_round):
            rows = by_round[rnd]
            if all(int(r["watermark_pct"]) >= 95 and int(r["pending_flag"]) == 0 for r in rows):
                stops[d] = rnd
                break
    return stops


def solve() -> dict[str, Any]:
    rules = run_cli("rules")
    depts: list[str] = list(rules["departments"])
    quotas: dict[str, int] = {k: int(v) for k, v in rules["dept_quotas"].items()}

    ledger: dict[str, dict[str, Any]] = {}
    cumulative_net: dict[str, int] = {d: 0 for d in depts}
    triaged_all: dict[str, str] = {}
    offsets_all: list[dict[str, Any]] = []
    wave1_stops: dict[str, int] = {}
    final_qc_policy: dict[str, int] = {}

    for wave in range(1, 6):
        st = run_cli("status")
        epoch = int(st["state_epoch"])
        etag = str(st["queue_etag"])
        if st.get("pending_handoff"):
            h = run_cli("sync-handoff", "--epoch", str(epoch), "--etag", etag)
            epoch = int(h["state_epoch"])
            etag = str(h["queue_etag"])

        bresp = run_cli("batches")
        epoch = int(bresp["state_epoch"])
        etag = str(bresp["queue_etag"])
        qc_policy: dict[str, int] = {k: int(v) for k, v in bresp["qc_policy"].items()}
        final_qc_policy = qc_policy
        batches: list[dict[str, Any]] = list(bresp["batches"])

        if wave == 1:
            wave1_stops = compute_wave1_stop_rounds(batches, depts)
            active_batches = [b for b in batches if int(b["scan_round"]) <= wave1_stops[b["dept"]]]
        else:
            active_batches = batches

        # Persist active batches into local cross-wave ledger before wave archives
        for b in active_batches:
            ledger[b["batch_id"]] = dict(b)

        wave_net: dict[str, int] = {d: 0 for d in depts}

        for b in active_batches:
            bid = str(b["batch_id"])
            action = triage_action_for(b, qc_policy)
            if action is not None:
                r = run_cli(
                    "triage-reject",
                    "--batch-id", bid,
                    "--action", action,
                    "--epoch", str(epoch),
                    "--etag", etag,
                )
                epoch = int(r["state_epoch"])
                etag = str(r["queue_etag"])
                triaged_all[bid] = action
            else:
                net_p = int(b["gross_pages"]) - int(b["blank_pages"])
                wave_net[b["dept"]] += net_p

            if b.get("rescan_of"):
                orig_id = str(b["rescan_of"])
                orig = ledger[orig_id]
                r = run_cli(
                    "offset-rescan",
                    "--batch-id", bid,
                    "--origin-batch", orig_id,
                    "--origin-dept", str(orig["dept"]),
                    "--origin-wave", str(orig["wave"]),
                    "--origin-gross-pages", str(orig["gross_pages"]),
                    "--epoch", str(epoch),
                    "--etag", etag,
                )
                epoch = int(r["state_epoch"])
                etag = str(r["queue_etag"])
                offsets_all.append({
                    "batch_id": bid,
                    "origin_batch": orig_id,
                    "origin_dept": str(orig["dept"]),
                    "origin_wave": int(orig["wave"]),
                    "origin_gross_pages": int(orig["gross_pages"]),
                })

        for d in depts:
            cmd = [
                "commit-tally",
                "--dept", d,
                "--net-pages", str(wave_net[d]),
                "--epoch", str(epoch),
                "--etag", etag,
            ]
            if wave == 1:
                cmd.extend(["--stop-round", str(wave1_stops[d])])
            r = run_cli(*cmd)
            epoch = int(r["state_epoch"])
            etag = str(r["queue_etag"])
            cumulative_net[d] += wave_net[d]

        sresp = run_cli("seal-wave", "--wave", str(wave), "--epoch", str(epoch), "--etag", etag)
        epoch = int(sresp["state_epoch"])
        etag = str(sresp["queue_etag"])

        if wave < 5:
            aresp = run_cli("advance-wave")
            epoch = int(aresp["state_epoch"])
            etag = str(aresp["queue_etag"])

    fresp = run_cli("finalize-shift", "--epoch", str(epoch), "--etag", etag)
    shift_checksum = str(fresp["shift_checksum"])

    dept_routing = {
        d: ("ARCHIVE_COMPLETE" if cumulative_net[d] >= quotas[d] else "DAY_SHIFT_CARRYOVER")
        for d in depts
    }
    offsets_all.sort(key=lambda x: x["batch_id"])

    report = {
        "shift_id": rules["shift_id"],
        "waves_completed": 5,
        "wave1_stop_rounds": wave1_stops,
        "final_qc_policy": final_qc_policy,
        "dept_net_pages": cumulative_net,
        "total_net_pages": sum(cumulative_net.values()),
        "triaged_rejects": dict(sorted(triaged_all.items())),
        "rescan_offsets": offsets_all,
        "dept_routing": dept_routing,
        "shift_checksum": shift_checksum,
    }
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    out_path = WORKSPACE / "night_shift_scan_report.json"
    out_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    solve()
