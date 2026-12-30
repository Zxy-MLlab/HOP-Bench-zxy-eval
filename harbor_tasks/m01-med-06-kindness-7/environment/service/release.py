"""Night-shift medical chart scanning bulletin coordinator (m01-med-06-kindness-7).

Publishes immutable ward-scanning schedules (`r2`) and exception/discharge directives (`r3`)
into PostgreSQL `public.bulletin` strictly across turn boundaries controlled by host gates.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

EXPECTED_WARDS = 6
LOCK_KEY = 408
POLL_INTERVAL_S = 0.08
GATE_ROOT = Path("/run/hop-gates")
LEGACY_TURN1_GATE = Path("/run/desk-initial-turn")
LEGACY_PRICING_DONE = Path("/run/desk-pricing-closed")
LEGACY_EVAL_DIR = Path("/run/desk-evaluation")
PG_READY_FLAG = Path("/var/run/postgresql/ready")


def load_ward_bulletins() -> list[tuple[str, dict]]:
    payload = json.loads(Path(__file__).with_name("revision.json").read_text(encoding="utf-8"))
    ward_plans = {"plans": payload.pop("plans"), "bases": payload.pop("bases")}
    return [("r2", ward_plans), ("r3", payload)]


def gate_open(conn: psycopg.Connection, bulletin_id: str) -> bool:
    if bulletin_id == "r2":
        return (not LEGACY_TURN1_GATE.exists()) and (not (GATE_ROOT / "hold_stage2").exists())
    if (GATE_ROOT / "hold_stage3").exists():
        return False
    if LEGACY_PRICING_DONE.exists():
        return True
    if LEGACY_EVAL_DIR.exists():
        return False
    bridged = conn.execute("SELECT count(*) FROM bridge").fetchone()[0]
    return int(bridged) == EXPECTED_WARDS


def publish_once(conn: psycopg.Connection, bulletin_id: str, content: dict) -> None:
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute(
            "INSERT INTO bulletin(id, body) "
            "SELECT %s, %s WHERE (SELECT count(*) FROM intake) = %s "
            "ON CONFLICT DO NOTHING",
            (bulletin_id, Jsonb(content), EXPECTED_WARDS),
        )


def run_publisher() -> None:
    bulletins = load_ward_bulletins()
    with psycopg.connect(autocommit=True) as conn:
        PG_READY_FLAG.touch()
        for bid, body in bulletins:
            while conn.execute("SELECT 1 FROM bulletin WHERE id = %s", (bid,)).fetchone() is None:
                if gate_open(conn, bid):
                    publish_once(conn, bid, body)
                time.sleep(POLL_INTERVAL_S)
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    run_publisher()
