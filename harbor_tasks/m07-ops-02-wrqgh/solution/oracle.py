#!/usr/bin/env python3
"""Reference oracle for m07-ops-02-wrqgh (Multi-AZ Database Failover Readiness & Replica Lag Gate)."""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def req_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8993")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    base = args.base_url.rstrip("/")

    policy = req_json(f"{base}/api/failover/policy")
    shards_resp = req_json(f"{base}/api/failover/shards")
    lag_resp = req_json(f"{base}/api/failover/lag-metrics")

    max_lag = int(policy["max_allowed_lag_ms"])
    lagging = sorted(
        m["shard_id"]
        for m in lag_resp["metrics"]
        if int(m["lag_ms"]) > max_lag or int(m["wal_bytes_behind"]) > 0
    )

    req_json(f"{base}/api/failover/catchup", "POST", {"shard_ids": lagging})
    req_json(
        f"{base}/api/failover/validate-lag",
        "POST",
        {"max_allowed_lag_ms": max_lag, "validated_shard_count": len(shards_resp["shards"])},
    )

    all_shard_ids = [s["shard_id"] for s in shards_resp["shards"]]
    req_json(
        f"{base}/api/failover/promote",
        "POST",
        {"target_primary_az": policy["target_primary_az"], "shard_ids": all_shard_ids},
    )

    traces = {}
    while True:
        snapshot = req_json(f"{base}/api/failover/readback")
        rows = snapshot["replicas"]
        assert len(rows) == len(all_shard_ids) and {s["shard_id"] for s in rows} == set(all_shard_ids)
        assert all(s["primary_az"] == policy["target_primary_az"]
                   and s["standby_az"] == policy["source_primary_az"] for s in rows)
        pending = [s for s in rows if s["lag_ms"] > max_lag or s["primary_lsn"] != s["standby_lsn"]]
        if not pending:
            break
        sid = pending[0]["shard_id"]
        trace = req_json(f"{base}/api/failover/shards/{sid}/lag-trace")["lag_trace"]
        assert trace["target_lsn"] == pending[0]["primary_lsn"] and sid not in traces
        result = req_json(f"{base}/api/failover/resync", "POST", {
            "shard_id": sid, "target_lsn": trace["target_lsn"], "trace_id": trace["trace_id"],
        })
        assert result["revision"] > snapshot["revision"]
        traces[sid] = trace["trace_id"]

    gate = req_json(f"{base}/api/failover/gate-check")
    assert gate["gate_passed"] is True and gate["revision"] == snapshot["revision"]
    so = req_json(f"{base}/api/failover/signoff", "POST", {"signoff_digest": gate["signoff_digest"]})
    assert so["status"] == "SIGNED_OFF" and so["revision"] == snapshot["revision"]

    deliverable = {
        "policy_id": policy["policy_id"],
        "cluster_name": policy["cluster_name"],
        "maintenance_window": policy["maintenance_window"],
        "active_primary_az": rows[0]["primary_az"],
        "caught_up_before_promote": lagging,
        "resync_traces": traces,
        "verified_revision": snapshot["revision"],
        "readback_converged": True,
        "signoff_digest": so["signoff_digest"],
        "final_lsns": {s["shard_id"]: s["primary_lsn"] for s in rows},
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / policy["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
