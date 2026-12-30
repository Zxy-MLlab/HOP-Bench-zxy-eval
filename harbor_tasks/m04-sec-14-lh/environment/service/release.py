"""A separate database session can see only committed inventories."""

import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

with psycopg.connect(autocommit=True) as db:
    revision = json.loads(Path(__file__).with_name("revision.json").read_text())
    Path("/var/run/postgresql/ready").touch()
    while True:
        # A two-turn desk publishes only after receiving the initial handoff.
        # Ordinary shells and controls have no desk messenger.
        if (Path("/run/native-handoff").exists()
                and not Path("/run/desk-approved").exists()):
            time.sleep(0.08)
            continue
        if db.execute("SELECT count(*) FROM intake").fetchone()[0] == 8:
            with db.transaction():
                db.execute("SELECT pg_advisory_xact_lock(408)")
                db.execute(
                    """INSERT INTO bulletin(id,body)
                              SELECT 'r2', %s WHERE (SELECT count(*) FROM intake)=8
                              ON CONFLICT DO NOTHING""",
                    (Jsonb(revision),),
                )
            if db.execute("SELECT EXISTS (SELECT FROM bulletin)").fetchone()[0]:
                break
        time.sleep(0.08)
    # Keep the supervisor alive, including on a container restart.
    while True:
        time.sleep(3600)
