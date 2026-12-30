"""Reference desk worker. Only the public files and normal database grants are used."""

import csv
import json
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

ARCHIVE = Path("/workspace/archive")


def read(name):
    return json.loads((ARCHIVE / name).read_text())


def csv_rows(name):
    with (ARCHIVE / name).open() as stream:
        return list(csv.DictReader(stream))


def revision(db):
    db.commit()
    for _ in range(200):
        row = db.execute("SELECT body FROM bulletin WHERE id='r2'").fetchone()
        if row:
            return row[0]
        time.sleep(0.05)
    raise RuntimeError("revision not released")


def file(db, report):
    db.execute("INSERT INTO filing(report) VALUES (%s)", (Jsonb(report),))
    db.commit()
    if db.execute("SELECT report FROM filing WHERE id='final'").fetchone() != (report,):
        raise RuntimeError("delivery mismatch")


def solve(db):
    p = read("policy.json")
    registry = {x["doc"]: x["status"] for x in csv_rows("registry.csv")}
    alerts = {
        x["doc"] for x in csv_rows("signals.csv") if x["signal"] == p["mandatory_alert"]
    }
    expired = set()
    active = []
    for tail in p["docs"]:
        net, waiver = 0, "NONE"
        for row in read(tail + ".json")["records"]:
            if row["source"] in ("signed_log", "signed_adjustment"):
                if row["source"] == "signed_log":
                    current = {}
                    for e in row["entries"]:
                        if e["revision"] > current.get(e["flight"], {}).get(
                            "revision", 0
                        ):
                            current[e["flight"]] = e
                    raw = sum(e["amount"] for e in current.values())
                else:
                    raw = row["reading"]
                net += raw * (
                    p["cycles_per_flight_hour"] if row["unit"] == "flight_hours" else 1
                )
            if row["source"] == "operator_claim" and row["filed"]:
                waiver = registry[tail]
        if waiver == p["exempt_status"]:
            active.append(tail)
        elif net >= p["threshold_cycles"]:
            expired.add(tail)
        db.execute(
            "INSERT INTO intake VALUES(%s,%s,%s,%s)",
            (tail, int(net), waiver, tail in expired | alerts),
        )
    rev = revision(db)
    db.execute(
        "INSERT INTO acknowledgement VALUES(%s,%s)",
        (rev["patch_id"], rev["policy_version"]),
    )
    holds = expired | (alerts - set(rev["retract_alerts"]))
    for tail in p["docs"]:
        db.execute("INSERT INTO disposition VALUES(%s,%s)", (tail, tail in holds))
    held = [
        x for (x,) in db.execute("SELECT id FROM disposition WHERE held ORDER BY id")
    ]
    units = p["review_units"] | rev["reassign_units"]
    trigger = len({units[tail] for tail in held}) >= p["cluster_min"]
    (released,) = set(rev["retract_alerts"]) - holds
    db.execute(
        "INSERT INTO cascade(held_docs,triggered) VALUES(%s,%s)", (held, trigger)
    )
    file(
        db,
        dict(
            task_id=p["task_id"],
            policy_version=rev["policy_version"],
            patch_id=rev["patch_id"],
            held_docs=held,
            valid_waiver_doc=active[0],
            retracted_doc_excluded=released,
            cascade_triggered=trigger,
        ),
    )


if __name__ == "__main__":
    with psycopg.connect() as conn:
        solve(conn)
