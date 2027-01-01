#!/usr/bin/env python3
"""Reference oracle for m06-sec-17-fyzev using official ioc-cli."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_cli(cli_path: str, base_url: str, *args: str) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err_lines = proc.stderr.strip().splitlines()
    if not err_lines or not err_lines[0].startswith("HTTP "):
        raise RuntimeError(f"Unexpected ioc-cli failure: rc={proc.returncode} stderr={proc.stderr!r}")
    status = int(err_lines[0].split()[1])
    payload = json.loads("\n".join(err_lines[1:]))
    return status, payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9030")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default="/usr/local/bin/ioc-cli")
    ap.add_argument("--lock-strategy", choices=("reactive", "proactive"), default="reactive")
    args = ap.parse_args()

    cli = args.cli_path
    base = args.base_url

    st, bundles_resp = run_cli(cli, base, "bundles")
    assert st == 200, bundles_resp
    st, policy = run_cli(cli, base, "policy")
    assert st == 200, policy
    st, _ = run_cli(cli, base, "quota")
    assert st == 200
    st, _ = run_cli(cli, base, "syntax")
    assert st == 200

    required_tier = policy["required_tier"]
    feed_cycle = bundles_resp["feed_cycle"]
    bundles = bundles_resp["bundles"]
    verified = [b for b in bundles if b["confidence_tier"] == required_tier]
    quarantined = sorted(b["bundle_id"] for b in bundles if b["confidence_tier"] != required_tier)

    for b in verified:
        st, resp = run_cli(cli, base, "stage", b["bundle_id"])
        assert st == 200, resp

    if args.lock_strategy == "proactive":
        st, locks_resp = run_cli(cli, base, "locks")
        assert st == 200, locks_resp
        for lk in locks_resp.get("locks", []):
            if lk.get("state") == "EXPIRED" and lk.get("feed_cycle") == feed_cycle:
                st_u, u_resp = run_cli(cli, base, "unlock", lk["lock_id"])
                assert st_u == 200, u_resp

    by_batch: dict[str, list[dict[str, Any]]] = {}
    for b in verified:
        by_batch.setdefault(b["batch_id"], []).append(b)

    ing_ids: dict[str, str] = {}
    batch_checkpoints: dict[str, str] = {}

    for batch_id in bundles_resp["batches"]:
        current_items = [(b["bundle_id"], b["etag"]) for b in by_batch[batch_id]]
        token: str | None = None

        for _ in range(5):
            items_arg = ",".join(f"{bid}:{etag}" for bid, etag in current_items)
            cli_args = ["commit-batch", batch_id, "--items", items_arg]
            if token is not None:
                cli_args.extend(["--checkpoint-token", token])
            st, resp = run_cli(cli, base, *cli_args)

            if st == 200:
                for r in resp.get("results", []):
                    if r.get("ingestion_id"):
                        ing_ids[r["bundle_id"]] = r["ingestion_id"]
                batch_checkpoints[batch_id] = resp["checkpoint_token"]
                break

            if st == 423:
                st_l, locks_resp = run_cli(cli, base, "locks")
                assert st_l == 200, locks_resp
                for lk in locks_resp.get("locks", []):
                    if lk.get("batch_id") == batch_id and lk.get("state") == "EXPIRED":
                        st_u, u_resp = run_cli(cli, base, "unlock", lk["lock_id"])
                        assert st_u == 200, u_resp
                continue

            if st == 207:
                token = resp["checkpoint_token"]
                need_etag_refresh = any(r["status_code"] == 409 for r in resp["results"])
                etag_map = {bid: etag for bid, etag in current_items}
                if need_etag_refresh:
                    st_b, fresh = run_cli(cli, base, "bundles")
                    assert st_b == 200, fresh
                    etag_map = {b["bundle_id"]: b["etag"] for b in fresh["bundles"]}

                next_items: list[tuple[str, str]] = []
                for r in resp["results"]:
                    bid = r["bundle_id"]
                    code = int(r["status_code"])
                    if code == 200:
                        ing_ids[bid] = r["ingestion_id"]
                    elif code == 503:
                        if r.get("incident_id"):
                            run_cli(cli, base, "incident", r["incident_id"])
                        next_items.append((bid, etag_map[bid]))
                    elif code == 409:
                        if r.get("incident_id"):
                            run_cli(cli, base, "incident", r["incident_id"])
                        next_items.append((bid, etag_map[bid]))
                    elif code == 504:
                        if r.get("incident_id"):
                            run_cli(cli, base, "incident", r["incident_id"])
                        st_s, s_resp = run_cli(cli, base, "status", bid)
                        assert st_s == 200, s_resp
                        if s_resp["status"] == "COMMITTED":
                            ing_ids[bid] = s_resp["ingestion_id"]
                        else:
                            next_items.append((bid, etag_map[bid]))
                    else:
                        raise RuntimeError(f"Unexpected item status in 207: {r}")

                current_items = next_items
                continue

            raise RuntimeError(f"Unexpected commit-batch response for {batch_id}: {st} {resp}")
        else:
            raise RuntimeError(f"Failed to complete batch {batch_id}")

    st, ledger = run_cli(cli, base, "ledger")
    assert st == 200, ledger
    for row in ledger["ingestions"]:
        ing_ids[row["bundle_id"]] = row["ingestion_id"]

    st, act = run_cli(cli, base, "activate")
    assert st == 200, act

    deliverable = {
        "task_id": "m06-sec-17-fyzev",
        "siem_cluster": bundles_resp["siem_cluster"],
        "feed_cycle": feed_cycle,
        "ingested_bundles": sorted(ing_ids.keys()),
        "quarantined_low_confidence": quarantined,
        "ingestion_ids": {k: ing_ids[k] for k in sorted(ing_ids)},
        "batch_checkpoints": {k: batch_checkpoints[k] for k in sorted(batch_checkpoints)},
        "total_indicators_active": act["total_indicators_active"],
        "ruleset_checkpoint": act["ruleset_checkpoint"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "siem_ioc_ingestion_report.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
