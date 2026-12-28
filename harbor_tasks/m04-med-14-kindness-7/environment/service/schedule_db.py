"""SQLite register and filing storage for the imaging downtime schedule service.

The register volumes, addenda, correction letters, locked snapshots,
certifications and the final filing live in one transactionally updated
database file. The HTTP service is the only process that opens it; the file
and its parent stay root-only.
"""
import json
import os
import sqlite3
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
SEED_PATH = SERVICE_DIR / 'seed.json'

SCHEMA_STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS meta (
      k TEXT PRIMARY KEY,
      v TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS owners (
      owner TEXT PRIMARY KEY,
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS groups (
      name TEXT PRIMARY KEY,
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS group_members (
      grp TEXT NOT NULL REFERENCES groups(name),
      owner TEXT NOT NULL REFERENCES owners(owner),
      pos INTEGER NOT NULL,
      PRIMARY KEY (grp, owner)
    )""",
    """CREATE TABLE IF NOT EXISTS volumes (
      name TEXT PRIMARY KEY,
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS volume_rows (
      volume TEXT NOT NULL REFERENCES volumes(name),
      pos INTEGER NOT NULL,
      owner TEXT NOT NULL REFERENCES owners(owner),
      row_id TEXT NOT NULL,
      rev INTEGER NOT NULL CHECK (rev >= 0),
      state TEXT NOT NULL CHECK (state IN ('POSTED', 'VOID', 'DRAFT')),
      day INTEGER NOT NULL,
      start INTEGER NOT NULL,
      duration INTEGER NOT NULL,
      unit TEXT NOT NULL CHECK (unit IN ('M', 'BLOCK')),
      reason TEXT NOT NULL CHECK (reason IN ('FAULT', 'MOVE', 'TEST')),
      PRIMARY KEY (volume, pos)
    )""",
    """CREATE TABLE IF NOT EXISTS addenda (
      volume TEXT NOT NULL REFERENCES volumes(name),
      pos INTEGER NOT NULL,
      owner TEXT NOT NULL REFERENCES owners(owner),
      rev INTEGER NOT NULL CHECK (rev >= 0),
      state TEXT NOT NULL CHECK (state IN ('SIGNED', 'DRAFT')),
      start_day INTEGER NOT NULL,
      end_day INTEGER NOT NULL,
      PRIMARY KEY (volume, pos)
    )""",
    """CREATE TABLE IF NOT EXISTS letter_groups (
      name TEXT PRIMARY KEY,
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS letter_rows (
      grp TEXT NOT NULL REFERENCES letter_groups(name),
      pos INTEGER NOT NULL,
      owner TEXT NOT NULL REFERENCES owners(owner),
      row_id TEXT NOT NULL,
      rev INTEGER NOT NULL CHECK (rev >= 0),
      state TEXT NOT NULL CHECK (state IN ('POSTED', 'VOID', 'DRAFT')),
      day INTEGER NOT NULL,
      start INTEGER NOT NULL,
      duration INTEGER NOT NULL,
      unit TEXT NOT NULL CHECK (unit IN ('M', 'BLOCK')),
      reason TEXT NOT NULL CHECK (reason IN ('FAULT', 'MOVE', 'TEST')),
      PRIMARY KEY (grp, pos)
    )""",
    """CREATE TABLE IF NOT EXISTS policy (
      k TEXT PRIMARY KEY,
      v TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS patch (
      k TEXT PRIMARY KEY,
      v TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS stamps (
      volume TEXT PRIMARY KEY REFERENCES volumes(name),
      stamp TEXT NOT NULL UNIQUE,
      seq INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS book (
      key TEXT PRIMARY KEY,
      volume TEXT NOT NULL REFERENCES volumes(name),
      rev INTEGER NOT NULL CHECK (rev >= 0),
      state TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS snapshots (
      round_no INTEGER PRIMARY KEY CHECK (round_no IN (1, 2)),
      items TEXT NOT NULL,
      groups TEXT NOT NULL,
      seq INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS certifications (
      grp TEXT PRIMARY KEY REFERENCES letter_groups(name),
      receipt TEXT NOT NULL UNIQUE,
      items TEXT NOT NULL,
      summary TEXT NOT NULL,
      seq INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS filings (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      seq INTEGER NOT NULL UNIQUE,
      items TEXT NOT NULL,
      groups TEXT NOT NULL,
      receipts TEXT NOT NULL,
      stamps TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS outbox (
      seq INTEGER PRIMARY KEY,
      records TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS service_state (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      phase INTEGER NOT NULL,
      seq INTEGER NOT NULL,
      seen TEXT NOT NULL,
      old_items TEXT NOT NULL,
      old_groups TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS snapshots_immutable_update
       BEFORE UPDATE ON snapshots BEGIN SELECT RAISE(ABORT, 'immutable snapshot'); END""",
    """CREATE TRIGGER IF NOT EXISTS snapshots_immutable_delete
       BEFORE DELETE ON snapshots BEGIN SELECT RAISE(ABORT, 'immutable snapshot'); END""",
    """CREATE TRIGGER IF NOT EXISTS certifications_immutable_update
       BEFORE UPDATE ON certifications BEGIN SELECT RAISE(ABORT, 'certified letter is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS certifications_immutable_delete
       BEFORE DELETE ON certifications BEGIN SELECT RAISE(ABORT, 'certified letter is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS filings_immutable_update
       BEFORE UPDATE ON filings BEGIN SELECT RAISE(ABORT, 'final filing is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS filings_immutable_delete
       BEFORE DELETE ON filings BEGIN SELECT RAISE(ABORT, 'final filing is locked'); END""",
]


def db_path():
    explicit = os.getenv('HOP_DATA')
    if explicit:
        return Path(explicit) / 'schedule.db'
    base = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
    return base / 'data' / 'schedule.db'


def _row_values(row):
    return (row['owner'], row['id'], row['rev'], row['state'], row['day'],
            row['start'], row['duration'], row['unit'], row['reason'])


def _seed(con):
    seed = json.loads(SEED_PATH.read_text(encoding='utf-8'))
    con.execute('INSERT INTO meta(k, v) VALUES (?, ?)', ('domain', seed['domain']))
    for ord_no, owner in enumerate(seed['owners']):
        con.execute('INSERT INTO owners(owner, ord) VALUES (?, ?)', (owner, ord_no))
    for ord_no, group in enumerate(seed['groups']):
        con.execute('INSERT INTO groups(name, ord) VALUES (?, ?)', (group['name'], ord_no))
        for pos, owner in enumerate(group['members']):
            con.execute('INSERT INTO group_members(grp, owner, pos) VALUES (?, ?, ?)',
                        (group['name'], owner, pos))
    for ord_no, name in enumerate(seed['volumes']):
        con.execute('INSERT INTO volumes(name, ord) VALUES (?, ?)', (name, ord_no))
    for row in seed['volume_rows']:
        con.execute(
            'INSERT INTO volume_rows(volume, pos, owner, row_id, rev, state, day, '
            'start, duration, unit, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (row['volume'], row['pos']) + _row_values(row))
    for item in seed['addenda']:
        con.execute(
            'INSERT INTO addenda(volume, pos, owner, rev, state, start_day, end_day) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (item['volume'], item['pos'], item['owner'], item['rev'], item['state'],
             item['start'], item['end']))
    for ord_no, name in enumerate(seed['letters']):
        con.execute('INSERT INTO letter_groups(name, ord) VALUES (?, ?)', (name, ord_no))
    for row in seed['letter_rows']:
        con.execute(
            'INSERT INTO letter_rows(grp, pos, owner, row_id, rev, state, day, '
            'start, duration, unit, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (row['grp'], row['pos']) + _row_values(row))
    con.execute("INSERT INTO policy(k, v) VALUES ('early', ?)", (seed['policy'],))
    con.execute("INSERT INTO patch(k, v) VALUES ('owners', ?)",
                (json.dumps(seed['patch']['owners']),))
    con.execute("INSERT INTO patch(k, v) VALUES ('days', ?)",
                (json.dumps(seed['patch']['days']),))
    con.execute("INSERT INTO patch(k, v) VALUES ('rule', ?)",
                (json.dumps(seed['patch']['rule']),))
    con.execute(
        'INSERT INTO service_state(id, phase, seq, seen, old_items, old_groups) '
        "VALUES (1, 0, 0, '[]', '{}', '{}')")
    con.execute("INSERT INTO meta(k, v) VALUES ('schema', '1')")


def connect():
    path = db_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = not path.exists()
    con = sqlite3.connect(path, isolation_level=None, timeout=10)
    con.execute('PRAGMA foreign_keys = ON')
    if fresh:
        os.chmod(path, 0o600)
    row = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='service_state'").fetchone()
    if row is None:
        for statement in SCHEMA_STATEMENTS:
            con.execute(statement)
    seeded = con.execute("SELECT v FROM meta WHERE k='seeded'").fetchone()
    if seeded is None:
        con.execute('BEGIN IMMEDIATE')
        try:
            _seed(con)
            con.execute("INSERT INTO meta(k, v) VALUES ('seeded', '1')")
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
    return con
