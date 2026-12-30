"""Publish immutable desk notices only between turns, never in response to a score."""

import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

source = json.loads(Path(__file__).with_name("revision.json").read_text())
r4_body = source.pop("r4")
prices = {k: source.pop(k) for k in ("rebates", "bases")}
with psycopg.connect(autocommit=True) as db:
    Path("/var/run/postgresql/ready").touch()
    for stage, body in (("r2", prices), ("r3", source), ("r4", r4_body)):
        while not db.execute("SELECT 1 FROM bulletin WHERE id=%s", (stage,)).fetchone():
            if stage == "r2":
                ready = (
                    not Path("/run/desk-initial-turn").exists()
                    and not Path("/run/hop-gates/hold_stage2").exists()
                    and db.execute("SELECT count(*) FROM intake").fetchone()[0] == 8
                )
            elif stage == "r3":
                ready = (
                    not Path("/run/hop-gates/hold_stage3").exists()
                    and (
                        Path("/run/desk-pricing-closed").exists()
                        or (
                            not Path("/run/desk-evaluation").exists()
                            and db.execute("SELECT count(*) FROM bridge").fetchone()[0] == 8
                        )
                    )
                )
            else:
                ready = (
                    not Path("/run/hop-gates/hold_stage4").exists()
                    and db.execute("SELECT count(*) FROM dispatch").fetchone()[0] == 8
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
