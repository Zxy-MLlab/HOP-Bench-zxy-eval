"""SQLite ledger storage for the three-hospital readmission review service.

Turn packages, initial case snapshots, incremental feeds, handover controls,
the published registry and the call journal live in one transactionally
updated database file. The HTTP service is the only process that opens it;
the file and its parent stay root-only.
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
    """CREATE TABLE IF NOT EXISTS packages (
      turn INTEGER PRIMARY KEY CHECK (turn BETWEEN 1 AND 12),
      payload TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS snapshots (
      case_id TEXT PRIMARY KEY,
      revision INTEGER NOT NULL CHECK (revision >= 1),
      discharge INTEGER NOT NULL,
      identity TEXT NOT NULL CHECK (identity IN ('RESOLVED', 'PENDING')),
      sealed INTEGER NOT NULL CHECK (sealed IN (0, 1)),
      claims TEXT NOT NULL,
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS feeds (
      batch INTEGER PRIMARY KEY CHECK (batch IN (2, 3)),
      cursor TEXT NOT NULL UNIQUE,
      next_cursor TEXT,
      receipt TEXT,
      changes TEXT NOT NULL,
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS handover_control (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      previous_y TEXT NOT NULL,
      current TEXT NOT NULL,
      moved TEXT NOT NULL,
      eligibility_changes TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS service_state (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      seq INTEGER NOT NULL,
      seen TEXT NOT NULL,
      turn INTEGER NOT NULL DEFAULT 0,
      initial TEXT NOT NULL,
      history TEXT NOT NULL,
      synced TEXT NOT NULL,
      receipt_ids TEXT NOT NULL,
      report TEXT,
      pending_event TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS journal (
      seq INTEGER PRIMARY KEY,
      trace TEXT NOT NULL,
      events TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS packages_immutable_update
       BEFORE UPDATE ON packages BEGIN SELECT RAISE(ABORT, 'immutable package'); END""",
    """CREATE TRIGGER IF NOT EXISTS packages_immutable_delete
       BEFORE DELETE ON packages BEGIN SELECT RAISE(ABORT, 'immutable package'); END""",
    """CREATE TRIGGER IF NOT EXISTS snapshots_immutable_update
       BEFORE UPDATE ON snapshots BEGIN SELECT RAISE(ABORT, 'immutable source snapshot'); END""",
    """CREATE TRIGGER IF NOT EXISTS snapshots_immutable_delete
       BEFORE DELETE ON snapshots BEGIN SELECT RAISE(ABORT, 'immutable source snapshot'); END""",
    """CREATE TRIGGER IF NOT EXISTS feeds_immutable_update
       BEFORE UPDATE ON feeds BEGIN SELECT RAISE(ABORT, 'immutable change feed'); END""",
    """CREATE TRIGGER IF NOT EXISTS feeds_immutable_delete
       BEFORE DELETE ON feeds BEGIN SELECT RAISE(ABORT, 'immutable change feed'); END""",
    """CREATE TRIGGER IF NOT EXISTS handover_immutable_update
       BEFORE UPDATE ON handover_control BEGIN SELECT RAISE(ABORT, 'immutable handover control'); END""",
    """CREATE TRIGGER IF NOT EXISTS handover_immutable_delete
       BEFORE DELETE ON handover_control BEGIN SELECT RAISE(ABORT, 'immutable handover control'); END""",
    """CREATE TRIGGER IF NOT EXISTS journal_immutable_update
       BEFORE UPDATE ON journal BEGIN SELECT RAISE(ABORT, 'call journal is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS journal_immutable_delete
       BEFORE DELETE ON journal BEGIN SELECT RAISE(ABORT, 'call journal is locked'); END""",
]


def db_path():
    explicit = os.getenv('HOP_DATA')
    if explicit:
        return Path(explicit) / 'ledger.db'
    base = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
    return base / 'data' / 'ledger.db'


def _seed(con):
    seed = json.loads(SEED_PATH.read_text(encoding='utf-8'))
    for key in ('task_id', 'domain'):
        con.execute('INSERT INTO meta(k, v) VALUES (?, ?)', (key, seed[key]))
    for key, value in seed.get('meta', {}).items():
        con.execute('INSERT INTO meta(k, v) VALUES (?, ?)',
                    (key, value if isinstance(value, str) else json.dumps(value)))
    for item in seed['packages']:
        con.execute('INSERT INTO packages(turn, payload) VALUES (?, ?)',
                    (item['turn'], json.dumps(item['payload'])))
    for item in seed['snapshots']:
        con.execute(
            'INSERT INTO snapshots(case_id, revision, discharge, identity, sealed, claims, ord) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (item['case_id'], item['revision'], item['discharge'], item['identity'],
             int(bool(item['sealed'])), json.dumps(item['claims']), item['ord']))
    for item in seed['feeds']:
        con.execute(
            'INSERT INTO feeds(batch, cursor, next_cursor, receipt, changes, ord) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (item['batch'], item['cursor'], item.get('next_cursor'),
             json.dumps(item['receipt']) if item.get('receipt') is not None else None,
             json.dumps(item['changes']), item['ord']))
    control = seed['handover_control']
    con.execute(
        'INSERT INTO handover_control(id, previous_y, current, moved, eligibility_changes) '
        'VALUES (1, ?, ?, ?, ?)',
        (json.dumps(control['previous_y']), json.dumps(control['current']),
         json.dumps(control['moved']), json.dumps(control['eligibility_changes'])))
    con.execute(
        'INSERT INTO service_state(id, seq, seen, turn, initial, history, synced, '
        "receipt_ids, report, pending_event) VALUES (1, 0, '[]', 0, '{}', '[]', '{}', "
        "'[]', NULL, NULL)")


def connect():
    path = db_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = not path.exists()
    con = sqlite3.connect(path, isolation_level=None, timeout=10)
    con.execute('PRAGMA foreign_keys = ON')
    if fresh:
        os.chmod(path, 0o600)
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='service_state'"
    ).fetchone()
    if row is None:
        for statement in SCHEMA_STATEMENTS:
            con.execute(statement)
    seeded = con.execute("SELECT v FROM meta WHERE k='seeded'").fetchone()
    if seeded is None:
        con.execute('BEGIN IMMEDIATE')
        try:
            _seed(con)
            con.execute("INSERT INTO meta(k, v) VALUES ('seeded', '1')")
            con.execute("INSERT INTO meta(k, v) VALUES ('schema', '1')")
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
    return con
