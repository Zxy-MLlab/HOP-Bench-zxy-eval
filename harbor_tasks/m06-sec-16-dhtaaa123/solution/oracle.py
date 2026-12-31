#!/usr/bin/env python3
"""Reference oracle for m06-sec-16-dhtaaa123 (Hardware HSM Secret-Backup Escrow 2PC Seal)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_bin: str, base_url: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, HSM_2PC_URL=base_url)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("HSM_2PC_URL", "http://127.0.0.1:9029"))
    ap.add_argument("--cli", default=os.environ.get("HSM_2PC_CLI", "hsm-2pc"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    rc, shards_resp = run_cli(a.cli, a.base_url, "list-shards")
    assert rc == 0, shards_resp
    rc, _ = run_cli(a.cli, a.base_url, "quorum-status")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "firmware-attest")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.base_url, "escrow-slots")
    assert rc == 0

    shards = shards_resp["shards"]
    attested = [s for s in shards if s["attestation_state"] == "ATTESTED"]
    blocked = sorted(s["shard_id"] for s in shards if s["attestation_state"] != "ATTESTED")

    for s in attested:
        rc, resp = run_cli(a.cli, a.base_url, "wrap", s["shard_id"])
        assert rc == 0, resp

    receipts: dict[str, str] = {}
    need_reconcile = False
    for s in attested:
        sid = s["shard_id"]
        etag = str(s.get("etag", "v1"))
        rc, resp = run_cli(a.cli, a.base_url, "seal", sid, "--etag", etag)
        if rc == 0:
            receipts[sid] = resp["escrow_receipt"]
        elif rc == 53:
            need_reconcile = True
            rc2, resp2 = run_cli(a.cli, a.base_url, "seal", sid, "--etag", etag)
            assert rc2 == 0, resp2
            receipts[sid] = resp2["escrow_receipt"]
        elif rc == 54:
            need_reconcile = True
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            rc_r, fresh = run_cli(a.cli, a.base_url, "list-shards")
            assert rc_r == 0, fresh
            fresh_etag = next(str(x["etag"]) for x in fresh["shards"] if x["shard_id"] == sid)
            rc2, resp2 = run_cli(a.cli, a.base_url, "seal", sid, "--etag", fresh_etag)
            assert rc2 == 0, resp2
            receipts[sid] = resp2["escrow_receipt"]
        else:
            raise RuntimeError(f"Unexpected seal exit {rc} for {sid}: {resp}")

    if need_reconcile:
        rc, ledger = run_cli(a.cli, a.base_url, "escrow-ledger")
        assert rc == 0, ledger
        for row in ledger["sealed"]:
            receipts[row["shard_id"]] = row["escrow_receipt"]

    rc, closed = run_cli(a.cli, a.base_url, "close-ceremony")
    assert rc == 0, closed

    deliverable = {
        "task_id": "m06-sec-16-dhtaaa123",
        "ceremony_id": shards_resp["ceremony_id"],
        "sealed_shards": sorted(receipts.keys()),
        "blocked_unverified_shards": blocked,
        "escrow_receipts": {k: receipts[k] for k in sorted(receipts)},
        "total_sealed_bits": closed["total_sealed_bits"],
        "ceremony_digest": closed["ceremony_digest"],
    }
    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "hsm_escrow_manifest.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
