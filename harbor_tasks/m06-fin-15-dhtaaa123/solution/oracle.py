#!/usr/bin/env python3
"""Reference oracle solver for m06-fin-15-dhtaaa123 via official curve-cli."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_bin() -> str:
    return os.environ.get("CURVE_CLI_BIN", "curve-cli")


def run_cli(*args: str) -> tuple[int, dict[str, Any], int]:
    """Run curve-cli and return (exit_code, parsed_json, http_status)."""
    cmd = [_cli_bin(), *args]
    if cmd[0].endswith(".py"):
        cmd = [sys.executable, "-IB", *cmd]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        data = json.loads(proc.stdout.strip()) if proc.stdout.strip() else {}
        return 0, data, 200
    err_line = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
    http_status = 0
    payload: dict[str, Any] = {"raw": err_line}
    if err_line.startswith("HTTP "):
        parts = err_line.split(" ", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            http_status = int(parts[1])
        if len(parts) == 3:
            try:
                payload = json.loads(parts[2])
            except json.JSONDecodeError:
                payload = {"raw": parts[2]}
    return proc.returncode, payload, http_status


def compute_summary(rows: list[dict[str, Any]], epoch: int) -> dict[str, Any]:
    spreads = [int(r["long"]) - int(r["short"]) for r in rows]
    min_sp = min(spreads)
    first_min = next(r["date"] for r, sp in zip(rows, spreads) if sp == min_sp)
    return {
        "count": len(rows),
        "inverted_days": sum(1 for sp in spreads if sp < 0),
        "min_spread_bps": min_sp,
        "first_min_date": first_min,
        "epoch": int(epoch),
    }


def unlock_expired_for_run(target_batch: str | None = None) -> list[str]:
    rc, data, _ = run_cli("locks")
    assert rc == 0, f"locks failed: {data}"
    released: list[str] = []
    for lk in data.get("locks", []):
        if (
            lk.get("expired") is True
            and lk.get("archive_scope") == "UST-CURVE-2024-FY"
            and lk.get("released") is False
            and (target_batch is None or lk.get("batch_id") == target_batch)
        ):
            urc, udata, _ = run_cli("unlock", lk["lock_id"])
            assert urc == 0, f"unlock failed: {udata}"
            released.append(lk["lock_id"])
    return released


def process_batch(bid: str) -> dict[str, Any]:
    for _ in range(12):
        rc, fetched, _ = run_cli("fetch", bid)
        assert rc == 0, f"fetch {bid} failed: {fetched}"
        summary = compute_summary(fetched["rows"], fetched["epoch"])
        version = int(fetched["version"])
        etag = str(fetched["etag"])
        idem_key = f"IDEM-CURVE-2024-{bid}-v{version}"

        s_rc, s_data, s_http = run_cli(
            "stage",
            bid,
            "--count", str(summary["count"]),
            "--inverted", str(summary["inverted_days"]),
            "--min-spread", str(summary["min_spread_bps"]),
            "--first-min", str(summary["first_min_date"]),
            "--epoch", str(summary["epoch"]),
            "--etag", etag,
            "--idem-key", idem_key,
        )
        if s_rc != 0:
            if s_http == 409:
                inc_id = s_data.get("incident_id")
                if inc_id:
                    run_cli("incident", inc_id)
                continue
            raise RuntimeError(f"Unexpected stage failure for {bid}: HTTP {s_http} {s_data}")

        stage_id = s_data["stage_id"]

        # Attempt commit loop (handles 423 lock without re-staging, 503 rollback+restage, 504 readback)
        for _ in range(6):
            c_rc, c_data, c_http = run_cli("commit", bid, "--stage-id", stage_id, "--idem-key", idem_key)
            if c_rc == 0:
                return {
                    **summary,
                    "version": version,
                    "commit_digest": c_data["commit_digest"],
                }
            inc_id = c_data.get("incident_id")
            if inc_id:
                run_cli("incident", inc_id)
            if c_http == 423:
                unlock_expired_for_run(target_batch=bid)
                continue
            if c_http == 503:
                rb_rc, rb_data, _ = run_cli("rollback", bid, "--stage-id", stage_id)
                assert rb_rc == 0, f"rollback {bid}/{stage_id} failed: {rb_data}"
                break  # Re-fetch / re-stage cleanly
            if c_http == 504:
                st_rc, st_data, _ = run_cli("status", bid)
                assert st_rc == 0, f"status {bid} failed: {st_data}"
                if st_data.get("ledger_committed"):
                    entry = st_data["ledger_entries"][-1]
                    return {
                        **summary,
                        "version": int(entry["version"]),
                        "commit_digest": entry["commit_digest"],
                    }
                break
            raise RuntimeError(f"Unexpected commit failure for {bid}: HTTP {c_http} {c_data}")

    raise RuntimeError(f"Exceeded recovery attempts for batch {bid}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--proactive-unlock", action="store_true", help="Check and release expired locks before committing")
    ap.add_argument("--output", default=os.environ.get("CURVE_OUTPUT_PATH", "/workspace/treasury_curve_archive.json"))
    args = ap.parse_args(argv)

    if args.proactive_unlock:
        unlock_expired_for_run(target_batch=None)

    rc, listing, _ = run_cli("list")
    assert rc == 0, f"list failed: {listing}"
    batch_ids = [b["batch_id"] for b in listing["batches"]]

    summaries: dict[str, Any] = {}
    for bid in batch_ids:
        summaries[bid] = process_batch(bid)

    rec_rc, rec_data, _ = run_cli("reconcile")
    assert rec_rc == 0, f"reconcile failed: {rec_data}"
    assert rec_data["committed_count"] == 12
    assert rec_data["dirty_stage_count"] == 0
    assert rec_data["unreleased_expired_locks"] == 0

    seal_rc, seal_data, _ = run_cli("seal")
    assert seal_rc == 0, f"seal failed: {seal_data}"

    lk_rc, lk_data, _ = run_cli("locks")
    assert lk_rc == 0, f"locks failed: {lk_data}"
    released_expired = sorted(
        lk["lock_id"]
        for lk in lk_data.get("locks", [])
        if lk.get("expired") is True
        and lk.get("archive_scope") == "UST-CURVE-2024-FY"
        and lk.get("released") is True
    )

    deliverable = {
        "task_id": "m06-fin-15-dhtaaa123",
        "archive_run_id": "UST-CURVE-2024-FY",
        "committed_batches": sorted(summaries.keys()),
        "total_observations": sum(v["count"] for v in summaries.values()),
        "total_inverted_days": sum(v["inverted_days"] for v in summaries.values()),
        "batch_summaries": {k: summaries[k] for k in sorted(summaries.keys())},
        "released_expired_locks": released_expired,
        "archive_seal": seal_data["archive_seal"],
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(deliverable, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
