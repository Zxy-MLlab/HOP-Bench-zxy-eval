#!/usr/bin/env python3
"""Reference oracle for m06-sec-07-kindness-7."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = os.environ.get("ARCHIVE_URL", "http://127.0.0.1:8789").rstrip("/")
REPORT_PATH = Path(os.environ.get("WORKSPACE", "/workspace")) / "archive_recovery_report.json"


def req(method: str, path: str, body: dict[str, Any] | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Content-Type": "application/json"} if data is not None else {}
    r = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        return e.code, (json.loads(raw) if raw.startswith("{") else {"raw": raw}), {k.lower(): v for k, v in e.headers.items()}


def run_oracle(reverse_order: bool = False) -> None:
    st, ho, _ = req("GET", "/api/handover")
    assert st == 200
    batches = list(reversed(ho["batches"])) if reverse_order else list(ho["batches"])
    out_batches = {}
    for b in batches:
        sa, app, ah = req("GET", f"/api/approvals/{b}")
        assert sa == 200
        if int(ah.get("x-replica-lag-sec", "0") or "0") > 0:
            sa, app, _ = req("GET", f"/api/approvals/{b}?consistency=primary")
            assert sa == 200
        approved: dict[str, int] = app["approved_mib"]
        sj, j, _ = req("GET", f"/api/journal/{b}")
        assert sj == 200
        committed: dict[str, int] = dict(j["committed"])
        amended, peer_posted = [], []

        for sid, target in sorted(approved.items()):
            if sid in committed and int(committed[sid]) != int(target):
                sm, _, _ = req("POST", "/api/allocations/amend", {"batch": b, "shard_id": sid, "expected_mib": int(committed[sid]), "target_mib": int(target)})
                assert sm == 200
                committed[sid] = int(target)
                amended.append(sid)

        gap = {sid: int(target) for sid, target in sorted(approved.items()) if sid not in committed}
        while gap:
            sp, _, ph = req("POST", "/api/allocations/post", {"batch": b, "allocations": gap})
            if sp == 200:
                committed.update(gap)
                gap = {}
            elif sp == 429:
                time.sleep(min(float(ph.get("retry-after", "0.5")), 1.0))
            elif sp in (503, 504):
                sj2, j2, _ = req("GET", f"/api/journal/{b}")
                assert sj2 == 200
                committed = dict(j2["committed"])
                gap = {sid: int(target) for sid, target in sorted(approved.items()) if sid not in committed}
            elif sp == 409:
                cur = 0
                while cur is not None:
                    shf, hf, _ = req("GET", f"/api/handoff/{b}?cursor={cur}")
                    assert shf == 200
                    for e in hf["entries"]:
                        if e.get("state") == "posted" and not e.get("stale"):
                            peer_posted.append(e["shard_id"])
                    cur = hf["next_cursor"]
                sj2, j2, _ = req("GET", f"/api/journal/{b}")
                assert sj2 == 200
                committed = dict(j2["committed"])
                gap = {sid: int(target) for sid, target in sorted(approved.items()) if sid not in committed}
            else:
                raise RuntimeError(f"Unexpected {sp} on {b}")

        assert req("POST", f"/api/batches/{b}/confirm", {})[0] == 200
        out_batches[b] = {
            "allocations": dict(sorted(committed.items())),
            "amended_shards": sorted(set(amended)),
            "peer_posted_shards": sorted(set(peer_posted)),
            "total_mib": sum(int(v) for v in committed.values()),
        }
    assert req("GET", "/api/balance")[0] == 200
    REPORT_PATH.write_text(json.dumps({
        "handover_id": ho["handover_id"],
        "batches": dict(sorted(out_batches.items())),
        "grand_total_mib": sum(v["total_mib"] for v in out_batches.values()),
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
