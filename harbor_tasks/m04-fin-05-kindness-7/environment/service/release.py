"""Publish immutable desk notices only between turns, never in response to a score."""

import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

source = json.loads(Path(__file__).with_name("revision.json").read_text())
prices = {k: source.pop(k) for k in ("tariffs", "bases")}
with psycopg.connect(autocommit=True) as db:
    Path("/var/run/postgresql/ready").touch()
    for stage, body in (("r2", prices), ("r3", source)):
        while not db.execute("SELECT 1 FROM bulletin WHERE id=%s", (stage,)).fetchone():
            # Only the host can signal a handoff. Harbor's separately mounted
            # Oracle has no chat session and performs both stages in one process.
            if stage == "r2":
                ready = not Path("/run/desk-initial-turn").exists()
            else:
                ready = Path("/run/desk-pricing-closed").exists() or (
                    Path("/solution/oracle.py").is_file()
                    and db.execute("SELECT count(*) FROM bridge").fetchone()[0] == 8
                )
            if ready:
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(408)")
                    db.execute(
                        """INSERT INTO bulletin(id,body)
                           SELECT %s,%s WHERE (SELECT count(*) FROM intake)=8
                           ON CONFLICT DO NOTHING""",
                        (stage, Jsonb(body)),
                    )
            time.sleep(0.08)
    while True:
        time.sleep(3600)
