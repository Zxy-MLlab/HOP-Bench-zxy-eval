#!/usr/bin/env python3
"""Initialize SQLite schema and Wave 1..5 cold-chain biobank state."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

INITIAL_RACKS = [
    # (rack_id, zone, max_capacity, allocated_slots, target_slots, unit_cost_usd, watt_per_slot)
    ("CRYO-ONC", "ZONE-A", 60, 10, 25, 120, 18),
    ("CRYO-HEM", "ZONE-A", 50, 10, 20, 100, 15),
    ("CRYO-NEU", "ZONE-B", 50, 5, 5, 140, 20),
    ("CRYO-IMM", "ZONE-B", 45, 5, 5, 110, 16),
    ("CRYO-VAC", "ZONE-C", 40, 5, 5, 90, 12),
]

WAVE_SCHEDULE = {
    1: {
        "usd_budget_cap": 3000,
        "thermal_watt_cap": 1100,
        "target_updates": {},
        "recall_wave": None,
        "recall_rack": None,
        "probe": ("PRB-W1-TEMP", "NORMAL", 2),
    },
    2: {
        "usd_budget_cap": 7500,
        "thermal_watt_cap": 1800,
        "target_updates": {"CRYO-NEU": 25, "CRYO-IMM": 20},
        "recall_wave": None,
        "recall_rack": None,
        "probe": ("PRB-W2-DRIFT", "DRIFT_FAILOVER", 2),
    },
    3: {
        "usd_budget_cap": 9200,
        "thermal_watt_cap": 2000,
        "target_updates": {"CRYO-HEM": 25, "CRYO-VAC": 20},
        "recall_wave": 1,
        "recall_rack": "CRYO-HEM",
        "probe": ("PRB-W3-POISON", "POISON_503", 3),
    },
    4: {
        "usd_budget_cap": 10500,
        "thermal_watt_cap": 2200,
        "target_updates": {"CRYO-ONC": 40, "CRYO-NEU": 20},
        "recall_wave": 2,
        "recall_rack": "CRYO-NEU",
        "probe": ("PRB-W4-TEMP", "NORMAL", 2),
    },
    5: {
        "usd_budget_cap": 12400,
        "thermal_watt_cap": 2400,
        "target_updates": {"CRYO-IMM": 35, "CRYO-VAC": 25},
        "recall_wave": 3,
        "recall_rack": "CRYO-VAC",
        "probe": ("PRB-W5-DRIFT", "DRIFT_FAILOVER", 2),
    },
}


def bootstrap_database(db_path: Path) -> None:
    if db_path.exists():
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE cryo_racks (
                rack_id TEXT PRIMARY KEY,
                zone TEXT NOT NULL,
                max_capacity INTEGER NOT NULL,
                allocated_slots INTEGER NOT NULL,
                target_slots INTEGER NOT NULL,
                unit_cost_usd INTEGER NOT NULL,
                watt_per_slot INTEGER NOT NULL
            );
            CREATE TABLE meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE allocation_batches (
                batch_id TEXT PRIMARY KEY,
                wave_id INTEGER NOT NULL,
                rack_id TEXT NOT NULL,
                slots INTEGER NOT NULL,
                unit_cost_usd INTEGER NOT NULL,
                total_cost_usd INTEGER NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                recalled INTEGER NOT NULL DEFAULT 0,
                reversed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE sensor_probes (
                probe_id TEXT PRIMARY KEY,
                wave_id INTEGER NOT NULL,
                mode TEXT NOT NULL,
                required_checks INTEGER NOT NULL,
                checks_done INTEGER NOT NULL DEFAULT 0,
                failover_done INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'PENDING'
            );
            CREATE TABLE audit_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                wave_id INTEGER NOT NULL,
                code TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            CREATE TABLE wave_config (
                wave_id INTEGER PRIMARY KEY,
                usd_budget_cap INTEGER NOT NULL,
                thermal_watt_cap INTEGER NOT NULL,
                target_updates_json TEXT NOT NULL,
                recall_wave INTEGER,
                recall_rack TEXT
            );
            """
        )
        conn.executemany(
            "INSERT INTO cryo_racks VALUES (?,?,?,?,?,?,?)",
            INITIAL_RACKS,
        )
        for wid, cfg in WAVE_SCHEDULE.items():
            conn.execute(
                "INSERT INTO wave_config VALUES (?,?,?,?,?,?)",
                (
                    wid,
                    cfg["usd_budget_cap"],
                    cfg["thermal_watt_cap"],
                    json.dumps(cfg["target_updates"], sort_keys=True),
                    cfg["recall_wave"],
                    cfg["recall_rack"],
                ),
            )
            pid, pmode, preq = cfg["probe"]
            conn.execute(
                "INSERT INTO sensor_probes(probe_id, wave_id, mode, required_checks, status) VALUES (?,?,?,?,?)",
                (pid, wid, pmode, preq, "PENDING"),
            )
        meta_rows = [
            ("current_round", "1"),
            ("total_rounds", "5"),
            ("api_calls_used", "0"),
            ("api_call_budget", "52"),
            ("usd_spent", "0"),
            ("max_batch_slots", "15"),
            ("stage1_ready", "0"),
            ("stage2_ready", "0"),
            ("stage3_ready", "0"),
            ("stage4_ready", "0"),
            ("final_sealed", "0"),
            ("premature_sealed", "0"),
            ("seal_code", ""),
        ]
        conn.executemany("INSERT INTO meta VALUES (?,?)", meta_rows)
        conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize cold-chain SQLite DB.")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)
    bootstrap_database(args.state_dir / "freezer.db")


if __name__ == "__main__":
    main()
