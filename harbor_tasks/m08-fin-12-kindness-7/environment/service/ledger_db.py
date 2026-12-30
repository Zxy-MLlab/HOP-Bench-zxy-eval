"""SQLite ledger storage for the warranty release handover service.

Wave tables, merged policy/source/job state, frozen lines, round history,
historical authority exceptions, filings and the call journal live in one
transactionally updated database file. The service runs as root; the file and
its parent stay root-only and the agent only sees business replies over HTTP.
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
    """CREATE TABLE IF NOT EXISTS dates (
      round INTEGER PRIMARY KEY CHECK (round BETWEEN 0 AND 3),
      cutoff TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS policy_wave (
      round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 3),
      ord INTEGER NOT NULL CHECK (ord >= 0),
      id TEXT NOT NULL,
      rev INTEGER NOT NULL CHECK (rev >= 1),
      p INTEGER NOT NULL CHECK (p BETWEEN 0 AND 10000),
      extra INTEGER NOT NULL CHECK (extra >= 0),
      PRIMARY KEY (round, ord)
    )""",
    """CREATE TABLE IF NOT EXISTS source_wave (
      round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 3),
      ord INTEGER NOT NULL CHECK (ord >= 0),
      id TEXT NOT NULL,
      rev INTEGER NOT NULL CHECK (rev >= 1),
      state TEXT NOT NULL CHECK (state IN ('OK', 'PAUSE', 'VOID')),
      issuer TEXT NOT NULL,
      valid_until TEXT NOT NULL,
      PRIMARY KEY (round, ord)
    )""",
    """CREATE TABLE IF NOT EXISTS job_wave (
      round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 3),
      ord INTEGER NOT NULL CHECK (ord >= 0),
      id TEXT NOT NULL,
      rev INTEGER NOT NULL CHECK (rev >= 1),
      x INTEGER NOT NULL CHECK (x >= 0),
      y INTEGER NOT NULL CHECK (y >= 0),
      z INTEGER NOT NULL CHECK (z >= 0),
      ref TEXT NOT NULL,
      PRIMARY KEY (round, ord)
    )""",
    """CREATE TABLE IF NOT EXISTS lock_plan (
      round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 2),
      ord INTEGER NOT NULL CHECK (ord >= 0),
      id TEXT NOT NULL,
      PRIMARY KEY (round, ord)
    )""",
    """CREATE TABLE IF NOT EXISTS sample_plan (
      resume_round INTEGER NOT NULL CHECK (resume_round BETWEEN 1 AND 3),
      ord INTEGER NOT NULL CHECK (ord >= 0),
      id TEXT NOT NULL,
      history_idx INTEGER NOT NULL CHECK (history_idx BETWEEN 0 AND 2),
      PRIMARY KEY (resume_round, ord)
    )""",
    """CREATE TABLE IF NOT EXISTS latest_policy (
      id TEXT PRIMARY KEY,
      rev INTEGER NOT NULL CHECK (rev >= 1),
      p INTEGER NOT NULL CHECK (p BETWEEN 0 AND 10000),
      extra INTEGER NOT NULL CHECK (extra >= 0)
    )""",
    """CREATE TABLE IF NOT EXISTS latest_source (
      id TEXT PRIMARY KEY,
      rev INTEGER NOT NULL CHECK (rev >= 1),
      state TEXT NOT NULL CHECK (state IN ('OK', 'PAUSE', 'VOID')),
      issuer TEXT NOT NULL,
      valid_until TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS latest_jobs (
      id TEXT PRIMARY KEY,
      rev INTEGER NOT NULL CHECK (rev >= 1),
      x INTEGER NOT NULL CHECK (x >= 0),
      y INTEGER NOT NULL CHECK (y >= 0),
      z INTEGER NOT NULL CHECK (z >= 0),
      ref TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS locked (
      id TEXT PRIMARY KEY,
      line TEXT NOT NULL CHECK (json_valid(line))
    )""",
    """CREATE TABLE IF NOT EXISTS history (
      round INTEGER PRIMARY KEY CHECK (round BETWEEN 0 AND 2),
      lines TEXT NOT NULL CHECK (json_valid(lines))
    )""",
    """CREATE TABLE IF NOT EXISTS timeline (
      job_id TEXT NOT NULL REFERENCES locked(id),
      round INTEGER NOT NULL CHECK (round BETWEEN 1 AND 3),
      state TEXT NOT NULL CHECK (state IN ('VOID', 'PAUSE')),
      PRIMARY KEY (job_id, round)
    )""",
    """CREATE TABLE IF NOT EXISTS read_tables (
      round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 3),
      table_name TEXT NOT NULL CHECK (table_name IN ('policy', 'jobs', 'source')),
      PRIMARY KEY (round, table_name)
    )""",
    """CREATE TABLE IF NOT EXISTS filings (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      receipt TEXT NOT NULL UNIQUE,
      seq INTEGER NOT NULL UNIQUE,
      lines TEXT NOT NULL CHECK (json_valid(lines)),
      audit TEXT NOT NULL CHECK (json_valid(audit)),
      totals TEXT NOT NULL CHECK (json_valid(totals)),
      timeline TEXT NOT NULL CHECK (json_valid(timeline))
    )""",
    """CREATE TABLE IF NOT EXISTS service_state (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      seq INTEGER NOT NULL CHECK (seq >= 0),
      seen TEXT NOT NULL CHECK (json_valid(seen)),
      round INTEGER NOT NULL CHECK (round BETWEEN 0 AND 3),
      paused INTEGER NOT NULL CHECK (paused IN (0, 1)),
      closed INTEGER NOT NULL CHECK (closed IN (0, 1)),
      writer INTEGER,
      ticket TEXT,
      memo TEXT CHECK (memo IS NULL OR json_valid(memo)),
      prior TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS journal (
      seq INTEGER PRIMARY KEY,
      snapshot TEXT NOT NULL CHECK (json_valid(snapshot)),
      trace TEXT NOT NULL CHECK (json_valid(trace)),
      events TEXT NOT NULL CHECK (json_valid(events))
    )""",
]

IMMUTABLE_TABLES = [
    ('meta', 'ledger metadata is locked'),
    ('dates', 'immutable cutoff calendar'),
    ('policy_wave', 'immutable policy feed'),
    ('source_wave', 'immutable authority feed'),
    ('job_wave', 'immutable job feed'),
    ('lock_plan', 'immutable lock plan'),
    ('sample_plan', 'immutable sample plan'),
    ('locked', 'frozen line is locked'),
    ('history', 'saved round history is locked'),
    ('timeline', 'historical exceptions are locked'),
    ('filings', 'final filing is locked'),
    ('journal', 'call journal is locked'),
]

for table, message in IMMUTABLE_TABLES:
    SCHEMA_STATEMENTS.append(
        f"""CREATE TRIGGER IF NOT EXISTS {table}_immutable_update
            BEFORE UPDATE ON {table} BEGIN SELECT RAISE(ABORT, '{message}'); END""")
    SCHEMA_STATEMENTS.append(
        f"""CREATE TRIGGER IF NOT EXISTS {table}_immutable_delete
            BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT, '{message}'); END""")

for table in ('latest_policy', 'latest_source', 'latest_jobs'):
    SCHEMA_STATEMENTS.append(
        f"""CREATE TRIGGER IF NOT EXISTS {table}_monotonic_rev
            BEFORE UPDATE ON {table}
            WHEN NEW.rev <= OLD.rev
            BEGIN SELECT RAISE(ABORT, 'revision must increase'); END""")

SCHEMA_STATEMENTS.append(
    """CREATE TRIGGER IF NOT EXISTS journal_append_only_seq
       BEFORE INSERT ON journal
       WHEN NEW.seq != (SELECT COALESCE(MAX(seq), 0) + 1 FROM journal)
       BEGIN SELECT RAISE(ABORT, 'journal sequence must be contiguous'); END""")


def db_path():
    explicit = os.getenv('HOP_DATA')
    if explicit:
        return Path(explicit) / 'ledger.sqlite'
    base = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
    return base / 'ledger.sqlite'


def _seed(con):
    seed = json.loads(SEED_PATH.read_text(encoding='utf-8'))
    for key in ('task_id', 'domain'):
        con.execute('INSERT INTO meta(k, v) VALUES (?, ?)', (key, seed[key]))
    for round_no, cutoff in enumerate(seed['dates']):
        con.execute('INSERT INTO dates(round, cutoff) VALUES (?, ?)', (round_no, cutoff))
    for item in seed['policy_wave']:
        con.execute(
            'INSERT INTO policy_wave(round, ord, id, rev, p, extra) VALUES (?, ?, ?, ?, ?, ?)',
            (item['round'], item['ord'], item['id'], item['rev'], item['p'], item['extra']))
    for item in seed['source_wave']:
        con.execute(
            'INSERT INTO source_wave(round, ord, id, rev, state, issuer, valid_until) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (item['round'], item['ord'], item['id'], item['rev'], item['state'],
             item['issuer'], item['valid_until']))
    for item in seed['job_wave']:
        con.execute(
            'INSERT INTO job_wave(round, ord, id, rev, x, y, z, ref) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (item['round'], item['ord'], item['id'], item['rev'], item['x'], item['y'],
             item['z'], item['ref']))
    for item in seed['lock_plan']:
        con.execute('INSERT INTO lock_plan(round, ord, id) VALUES (?, ?, ?)',
                    (item['round'], item['ord'], item['id']))
    for item in seed['sample_plan']:
        con.execute(
            'INSERT INTO sample_plan(resume_round, ord, id, history_idx) VALUES (?, ?, ?, ?)',
            (item['resume_round'], item['ord'], item['id'], item['history_idx']))
    con.execute(
        "INSERT INTO service_state(id, seq, seen, round, paused, closed, writer, ticket, "
        "memo, prior) VALUES (1, 0, '[]', 0, 0, 0, NULL, NULL, NULL, NULL)")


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
