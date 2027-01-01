#!/usr/bin/env python3
"""Reference oracle for m06-sec-16-dhtaaa123 (HSM FIPS-L3 Escrow Ceremony)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_bin: str, sock_path: str, *args: str) -> tuple[int, dict]:
    env = dict(os.environ, HSM_ESCROW_SOCK=sock_path)
    cmd = [sys.executable, "-B", cli_bin, *args] if os.name == "nt" else [cli_bin, *args]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env)
    raw = p.stdout.strip()
    if p.returncode != 0 and not raw:
        err = p.stderr.strip()
        if err.startswith("HTTP "):
            parts = err.split(" ", 2)
            raw = parts[2] if len(parts) >= 3 else ""
        else:
            raw = err
    return p.returncode, (json.loads(raw) if raw else {})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sock", default=os.environ.get("HSM_ESCROW_SOCK", "/run/hsm-escrow/rpc.sock"))
    ap.add_argument("--cli", default=os.environ.get("HSM_2PC_CLI", "hsm-2pc"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--lock-strategy", choices=("proactive", "reactive"), default="proactive")
    a = ap.parse_args()

    rc, shards_resp = run_cli(a.cli, a.sock, "list-shards")
    assert rc == 0, shards_resp
    rc, _ = run_cli(a.cli, a.sock, "quorum-status")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.sock, "firmware-attest")
    assert rc == 0
    rc, _ = run_cli(a.cli, a.sock, "escrow-slots")
    assert rc == 0

    if a.lock_strategy == "proactive":
        rc, locks_resp = run_cli(a.cli, a.sock, "locks")
        assert rc == 0, locks_resp
        for lk in locks_resp.get("locks", []):
            if lk.get("expired") is True:
                rc_rel, rel_resp = run_cli(a.cli, a.sock, "release-lock", lk["lock_id"])
                assert rc_rel == 0, rel_resp

    shards = shards_resp["shards"]
    attested = [s for s in shards if s["attestation_state"] == "ATTESTED"]
    blocked = sorted(s["shard_id"] for s in shards if s["attestation_state"] != "ATTESTED")

    for s in attested:
        rc, resp = run_cli(a.cli, a.sock, "wrap", s["shard_id"])
        assert rc == 0, resp

    receipts: dict[str, str] = {}
    for s in attested:
        sid = s["shard_id"]
        etag = str(s.get("etag", "v1"))
        rc, resp = run_cli(a.cli, a.sock, "seal", sid, "--etag", etag)
        if rc == 0:
            receipts[sid] = resp["escrow_receipt"]
        elif rc == 23:
            # 423 slot_locked -> inspect locks, release ONLY expired lock, then retry seal
            rc_l, locks_resp = run_cli(a.cli, a.sock, "locks")
            assert rc_l == 0, locks_resp
            for lk in locks_resp.get("locks", []):
                if lk.get("expired") is True and lk.get("slot") == s.get("slot"):
                    rc_rel, rel_resp = run_cli(a.cli, a.sock, "release-lock", lk["lock_id"])
                    assert rc_rel == 0, rel_resp
            rc2, resp2 = run_cli(a.cli, a.sock, "seal", sid, "--etag", etag)
            assert rc2 == 0, resp2
            receipts[sid] = resp2["escrow_receipt"]
        elif rc == 53:
            # 503 pre-commit -> inspect incident telemetry to confirm not committed, then retry
            rc_inc, inc = run_cli(a.cli, a.sock, "incident", sid)
            assert rc_inc == 0 and inc["incident"]["wal_committed"] is False, inc
            rc2, resp2 = run_cli(a.cli, a.sock, "seal", sid, "--etag", etag)
            assert rc2 == 0, resp2
            receipts[sid] = resp2["escrow_receipt"]
        elif rc == 54:
            # 504 post-commit dropped receipt -> inspect incident telemetry, DO NOT retry seal!
            rc_inc, inc = run_cli(a.cli, a.sock, "incident", sid)
            assert rc_inc == 0 and inc["incident"]["wal_committed"] is True, inc
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            # 409 etag drift -> refresh etag and retry
            rc_r, fresh = run_cli(a.cli, a.sock, "list-shards")
            assert rc_r == 0, fresh
            fresh_etag = next(str(x["etag"]) for x in fresh["shards"] if x["shard_id"] == sid)
            rc2, resp2 = run_cli(a.cli, a.sock, "seal", sid, "--etag", fresh_etag)
            assert rc2 == 0, resp2
            receipts[sid] = resp2["escrow_receipt"]
        else:
            raise RuntimeError(f"Unexpected seal exit {rc} for {sid}: {resp}")

    # Always reconcile full escrow ledger before closing ceremony
    rc, ledger = run_cli(a.cli, a.sock, "escrow-ledger")
    assert rc == 0, ledger
    for row in ledger["sealed"]:
        receipts[row["shard_id"]] = row["escrow_receipt"]

    rc, closed = run_cli(a.cli, a.sock, "close-ceremony")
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
