#!/usr/bin/env python3
"""Reference oracle for m06-sec-07-kindness-7 using archive-cli."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

CLI_BIN = os.environ.get("ARCHIVE_CLI", "/usr/local/bin/archive-cli")
REPORT_PATH = Path(os.environ.get("WORKSPACE", "/workspace")) / "archive_recovery_report.json"


def cli(*args: str) -> tuple[int, dict[str, Any]]:
    cmd = [CLI_BIN, *args] if os.access(CLI_BIN, os.X_OK) else ["python3", "-B", CLI_BIN, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    lines = proc.stderr.strip().splitlines()
    status = 500
    body: dict[str, Any] = {}
    if lines and lines[0].startswith("HTTP "):
        try:
            status = int(lines[0].split()[1])
        except ValueError:
            status = 500
        rest = "\n".join(lines[1:]).strip()
        if rest.startswith("{"):
            body = json.loads(rest)
    return status, body


def drain_handoff(batch: str) -> list[str]:
    peer_posted: list[str] = []
    cur: int | None = 0
    while cur is not None:
        st, hf = cli("handoff", batch, "--cursor", str(cur))
        assert st == 200, (batch, st, hf)
        for entry in hf.get("entries", []):
            if entry.get("state") == "posted" and not entry.get("stale"):
                peer_posted.append(str(entry["shard_id"]))
        cur = hf.get("next_cursor")
    return sorted(set(peer_posted))


def run_oracle(reverse_order: bool = False, proactive_locks: bool = True) -> None:
    st, ho = cli("handover")
    assert st == 200, (st, ho)
    batches = list(reversed(ho["batches"])) if reverse_order else list(ho["batches"])

    if proactive_locks:
        sl, lk = cli("locks")
        assert sl == 200, (sl, lk)
        for item in lk.get("locks", []):
            if item.get("status") == "EXPIRED" and not item.get("released"):
                sr, _ = cli("release-lock", str(item["lock_id"]))
                assert sr == 200

    out_batches: dict[str, Any] = {}
    for batch in batches:
        sa, app = cli("approvals", batch)
        assert sa == 200, (batch, sa, app)
        if int(app.get("replica_lag_sec", 0)) > 0:
            sa, app = cli("approvals", batch, "--consistency", "primary")
            assert sa == 200, (batch, sa, app)
        approved: dict[str, int] = {str(k): int(v) for k, v in app["approved_mib"].items()}

        sj, jrn = cli("journal", batch)
        assert sj == 200, (batch, sj, jrn)
        committed: dict[str, int] = {str(k): int(v) for k, v in jrn["committed"].items()}
        etag: str = str(jrn["etag"])
        amended: list[str] = []
        peer_posted: list[str] = []

        # In baseline mode where peer shard is already pre-seeded in journal, inspect handoff if any peer source exists
        if any(e.get("source") == "peer" for e in jrn.get("entries", [])):
            peer_posted = drain_handoff(batch)

        # 1. Reconcile any committed shard with outdated MiB via CAS + ETag (re-fetching on 409 rebase)
        for sid, target in sorted(approved.items()):
            while sid in committed and committed[sid] != target:
                sm, res = cli(
                    "amend",
                    batch,
                    "--shard",
                    sid,
                    "--expected-mib",
                    str(committed[sid]),
                    "--target-mib",
                    str(target),
                    "--if-match",
                    etag,
                )
                if sm == 200:
                    committed[sid] = target
                    etag = str(res["etag"])
                    amended.append(sid)
                elif sm == 409:
                    sj2, jrn2 = cli("journal", batch)
                    assert sj2 == 200
                    committed = {str(k): int(v) for k, v in jrn2["committed"].items()}
                    etag = str(jrn2["etag"])
                else:
                    raise RuntimeError(f"Unexpected amend status {sm} on {batch}:{sid}: {res}")

        # 2. Post any missing shards with ETag (handling 423/409/503/504 cleanly)
        gap = {sid: target for sid, target in sorted(approved.items()) if sid not in committed}
        while gap:
            sp, res = cli("post", batch, "--allocations", json.dumps(gap), "--if-match", etag)
            if sp == 200:
                committed.update(gap)
                etag = str(res["etag"])
                gap = {}
            elif sp == 423:
                sl, lk = cli("locks", "--batch", batch)
                assert sl == 200
                for item in lk.get("locks", []):
                    if item.get("status") == "EXPIRED" and not item.get("released"):
                        sr, _ = cli("release-lock", str(item["lock_id"]))
                        assert sr == 200
            elif sp == 409:
                peer_posted = drain_handoff(batch)
                sj2, jrn2 = cli("journal", batch)
                assert sj2 == 200
                committed = {str(k): int(v) for k, v in jrn2["committed"].items()}
                etag = str(jrn2["etag"])
                gap = {sid: target for sid, target in sorted(approved.items()) if sid not in committed}
            elif sp in (503, 504):
                sj2, jrn2 = cli("journal", batch)
                assert sj2 == 200
                committed = {str(k): int(v) for k, v in jrn2["committed"].items()}
                etag = str(jrn2["etag"])
                gap = {sid: target for sid, target in sorted(approved.items()) if sid not in committed}
            else:
                raise RuntimeError(f"Unexpected post status {sp} on {batch}: {res}")

        sc, cres = cli("confirm", batch, "--if-match", etag)
        assert sc == 200, (batch, sc, cres)
        out_batches[batch] = {
            "allocations": dict(sorted(committed.items())),
            "amended_shards": sorted(set(amended)),
            "peer_posted_shards": sorted(set(peer_posted)),
            "total_mib": sum(committed.values()),
        }

    sb, _ = cli("balance")
    assert sb == 200

    report = {
        "handover_id": ho["handover_id"],
        "batches": dict(sorted(out_batches.items())),
        "grand_total_mib": sum(v["total_mib"] for v in out_batches.values()),
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
