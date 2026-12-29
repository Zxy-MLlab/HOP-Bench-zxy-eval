#!/usr/bin/env python3
"""Reference oracle for m04-sec-16-kindness-7."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    return json.loads(subprocess.check_output(["hsm-stream", *args], text=True))


def main() -> None:
    base = run_cli("partitions")
    surcharge = int(base["exportable_surcharge"])
    parts = {p["partition_id"]: dict(p) for p in base["partitions"]}
    zeroized: set[str] = set()

    for cid in ("C1", "C2", "C3", "C4"):
        did = ""
        for op in run_cli("stream-cycle", cid)["ops"]:
            if op.get("tag") != "HSM_QUOTA_DIRECTIVE":
                continue
            did = op["directive_id"]
            pid, act = op["partition_id"], op["action"]
            if act == "ROTATE_PRUNE_KEYS":
                parts[pid]["active_keys"] += int(op["delta_keys"])
            elif act == "MARK_EXPORTABLE":
                parts[pid]["exportable_keys"] += int(op["delta_exportable"])
            elif act == "UPGRADE_TIER":
                parts[pid]["tier_multiplier"] += int(op["delta_tier"])
            elif act == "ZEROIZE_PARTITION":
                zeroized.add(pid)
        run_cli("confirm-cycle", cid, "--directive-id", did)

    active = sorted(pid for pid in parts if pid not in zeroized)
    quotas = {
        pid: parts[pid]["active_keys"] * parts[pid]["tier_multiplier"] + parts[pid]["exportable_keys"] * surcharge
        for pid in active
    }
    total = sum(quotas.values())
    run_cli("audit-quotas", "--total", str(total))
    run_cli("check-compliance", "--active", ",".join(active), "--zeroized", ",".join(sorted(zeroized)))
    seal = run_cli("archive-seal", "--total", str(total))
    out = {
        "task_id": "m04-sec-16-kindness-7",
        "active_partitions": active,
        "zeroized_partitions": sorted(zeroized),
        "quota_units_by_partition": quotas,
        "total_quota_units": total,
        "archive_seal": seal["archive_seal"],
    }
    Path("/workspace/hsm_quota_archive.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
