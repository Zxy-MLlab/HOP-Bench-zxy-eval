"""Static domain dataset for Multi-AZ Database Failover Readiness & Replica Lag Gate."""

from __future__ import annotations

import hashlib
import json

POLICY = {
    "policy_id": "SRE-MULTIAZ-FAILOVER-2026.9",
    "cluster_name": "prod-core-pg16-us-east",
    "maintenance_window": "MW-2026-12-28-0400Z",
    "source_primary_az": "us-east-1a",
    "target_primary_az": "us-east-1b",
    "max_allowed_lag_ms": 250,
    "require_post_promotion_readback": True,
    "require_post_resync_readback": True,
    "deliverable_filename": "az_failover_signoff_report.json",
}

SHARDS = [
    {
        "shard_id": "SHARD-ORD-01",
        "service_domain": "orders",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 8402100,
        "standby_lsn": 8402100,
        "lag_ms": 42,
    },
    {
        "shard_id": "SHARD-USR-02",
        "service_domain": "identity",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 9114500,
        "standby_lsn": 9114500,
        "lag_ms": 65,
    },
    {
        "shard_id": "SHARD-PAY-03",
        "service_domain": "payments",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 7750400,
        "standby_lsn": 7741200,
        "lag_ms": 620,
    },
    {
        "shard_id": "SHARD-CAT-04",
        "service_domain": "catalog",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 5208900,
        "standby_lsn": 5208900,
        "lag_ms": 38,
    },
    {
        "shard_id": "SHARD-INV-05",
        "service_domain": "inventory",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 6632000,
        "standby_lsn": 6632000,
        "lag_ms": 95,
    },
    {
        "shard_id": "SHARD-LED-06",
        "service_domain": "ledger",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 4891200,
        "standby_lsn": 4883600,
        "lag_ms": 490,
    },
    {
        "shard_id": "SHARD-SHP-07",
        "service_domain": "shipping",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 3104400,
        "standby_lsn": 3104400,
        "lag_ms": 51,
    },
    {
        "shard_id": "SHARD-TAX-08",
        "service_domain": "tax_engine",
        "primary_az": "us-east-1a",
        "standby_az": "us-east-1b",
        "primary_lsn": 2987600,
        "standby_lsn": 2987600,
        "lag_ms": 29,
    },
]

POST_PROMOTION_DRIFT = {
    "trace_id": "LAG-INV05-7741",
    "shard_id": "SHARD-INV-05",
    "new_primary_az": "us-east-1b",
    "new_standby_az": "us-east-1a",
    "target_lsn": 6646800,
    "drifted_replica_lsn": 6632000,
    "wal_bytes_behind": 14800,
    "lag_ms": 840,
    "root_cause": "post_switchover_wal_receiver_stall_on_demoted_az_a",
}


# A new shipping write follows inventory recovery. Its lag in milliseconds
# remains within the cap even though the demoted replica is behind in WAL.
FOLLOWUP_DRIFT = {
    "trace_id": "LAG-SHP07-7826",
    "shard_id": "SHARD-SHP-07",
    "new_primary_az": "us-east-1b",
    "new_standby_az": "us-east-1a",
    "target_lsn": 3108500,
    "drifted_replica_lsn": 3104400,
    "wal_bytes_behind": 4100,
    "lag_ms": 145,
    "root_cause": "shipping_outbox_wal_commit_after_inventory_recovery",
}


def compute_signoff_digest(final_lsns: dict[str, int], traces: dict[str, str], revision: int) -> str:
    payload = {
        "policy_id": POLICY["policy_id"],
        "maintenance_window": POLICY["maintenance_window"],
        "revision": revision,
        "resync_traces": traces,
        "final_lsns": {k: int(final_lsns[k]) for k in sorted(final_lsns)},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]
