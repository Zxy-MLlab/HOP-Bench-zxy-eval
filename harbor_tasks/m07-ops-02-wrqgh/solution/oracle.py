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

    rb1 = req_json(f"{base}/api/failover/readback")
    assert rb1["readback_status"] == "DRIFT_DETECTED", rb1
    drifted_shard = rb1["drifted_shards"][0]["shard_id"]

    trace_resp = req_json(f"{base}/api/failover/shards/{drifted_shard}/lag-trace")
    trace = trace_resp["lag_trace"]
    assert trace is not None, trace_resp

    req_json(
        f"{base}/api/failover/resync",
        "POST",
        {
            "shard_id": drifted_shard,
            "target_lsn": int(trace["target_lsn"]),
            "trace_id": trace["trace_id"],
        },
    )

    rb2 = req_json(f"{base}/api/failover/readback")
    assert rb2["readback_status"] == "CONVERGED", rb2

    gate = req_json(f"{base}/api/failover/gate-check")
    assert gate["gate_passed"] is True, gate

    signoff_digest = gate["signoff_digest"]
    so = req_json(f"{base}/api/failover/signoff", "POST", {"signoff_digest": signoff_digest})
    assert so["status"] == "SIGNED_OFF", so

    deliverable = {
        "policy_id": policy["policy_id"],
        "cluster_name": policy["cluster_name"],
        "maintenance_window": policy["maintenance_window"],
        "active_primary_az": gate["active_primary_az"],
        "caught_up_before_promote": lagging,
        "resynced_shard": drifted_shard,
        "trace_id": trace["trace_id"],
        "readback_converged": True,
        "signoff_digest": signoff_digest,
        "final_lsns": gate["final_lsns"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / policy["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
