"""SQLite ledger storage for the rebate batch closing service.

Source pages, latest source evidence, drafts, published runs, desk receipts,
confirmations, postings, filings and the call journal live in one
transactionally updated database file. The HTTP service is the only process
that opens it; the file and its parent stay root-only.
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
    """CREATE TABLE IF NOT EXISTS limits (
      desk TEXT PRIMARY KEY,
      amount INTEGER NOT NULL CHECK (amount >= 0),
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS merchant_caps (
      merchant TEXT PRIMARY KEY,
      amount INTEGER NOT NULL CHECK (amount >= 0)
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
      key TEXT PRIMARY KEY,
      desk TEXT NOT NULL REFERENCES limits(desk),
      local_no INTEGER NOT NULL CHECK (local_no > 0),
      need INTEGER NOT NULL CHECK (need > 0),
      unit INTEGER NOT NULL CHECK (unit > 0),
      priority INTEGER NOT NULL,
      merchant TEXT NOT NULL REFERENCES merchant_caps(merchant),
      locked INTEGER NOT NULL CHECK (locked >= 0 AND locked % unit = 0),
      rate INTEGER NOT NULL CHECK (rate BETWEEN 0 AND 10000),
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS source_pages (
      round INTEGER NOT NULL CHECK (round IN (0, 1)),
      page INTEGER NOT NULL CHECK (page >= 0),
      pos INTEGER NOT NULL CHECK (pos BETWEEN 0 AND 7),
      key TEXT NOT NULL REFERENCES jobs(key),
      source TEXT NOT NULL CHECK (source IN ('A', 'B')),
      version INTEGER NOT NULL CHECK (version >= 0),
      attempt INTEGER NOT NULL CHECK (attempt >= 0),
      row_id TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('OK', 'SCOPE_DENIED')),
      value INTEGER CHECK (value IS NULL OR value >= 0),
      PRIMARY KEY (round, page, pos)
    )""",
    """CREATE TABLE IF NOT EXISTS desk_wait (
      desk TEXT PRIMARY KEY REFERENCES limits(desk),
      pending_polls INTEGER NOT NULL CHECK (pending_polls >= 0),
      ord INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS desk_lag (
      desk TEXT NOT NULL REFERENCES limits(desk),
      key TEXT NOT NULL REFERENCES jobs(key),
      ord INTEGER NOT NULL,
      PRIMARY KEY (desk, key)
    )""",
    """CREATE TABLE IF NOT EXISTS latest_sources (
      key TEXT NOT NULL REFERENCES jobs(key),
      source TEXT NOT NULL CHECK (source IN ('A', 'B')),
      version INTEGER NOT NULL CHECK (version >= 0),
      attempt INTEGER NOT NULL CHECK (attempt >= 0),
      row_id TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('OK', 'SCOPE_DENIED')),
      value INTEGER CHECK (value IS NULL OR value >= 0),
      PRIMARY KEY (key, source)
    )""",
    """CREATE TABLE IF NOT EXISTS baseline_sources (
      key TEXT NOT NULL REFERENCES jobs(key),
      source TEXT NOT NULL CHECK (source IN ('A', 'B')),
      version INTEGER NOT NULL CHECK (version >= 0),
      attempt INTEGER NOT NULL CHECK (attempt >= 0),
      row_id TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('OK', 'SCOPE_DENIED')),
      value INTEGER CHECK (value IS NULL OR value >= 0),
      PRIMARY KEY (key, source)
    )""",
    """CREATE TABLE IF NOT EXISTS drafts (
      id TEXT PRIMARY KEY,
      lines TEXT NOT NULL,
      seq INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS runs (
      run_id TEXT PRIMARY KEY,
      draft_id TEXT NOT NULL REFERENCES drafts(id),
      lines TEXT NOT NULL,
      seq INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS period_posting (
      key TEXT PRIMARY KEY REFERENCES jobs(key),
      provisional INTEGER NOT NULL,
      reversal INTEGER NOT NULL DEFAULT 0,
      posted INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS desk_polls (
      desk TEXT PRIMARY KEY REFERENCES limits(desk),
      count INTEGER NOT NULL DEFAULT 0 CHECK (count >= 0)
    )""",
    """CREATE TABLE IF NOT EXISTS receipts (
      id INTEGER PRIMARY KEY,
      owner_desk TEXT NOT NULL REFERENCES limits(desk),
      ord REAL NOT NULL,
      desk TEXT NOT NULL,
      run_id TEXT NOT NULL,
      step INTEGER NOT NULL,
      state TEXT NOT NULL CHECK (state = 'DONE'),
      ticket TEXT NOT NULL UNIQUE,
      lines TEXT,
      seq INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS acks (
      desk TEXT PRIMARY KEY REFERENCES limits(desk),
      ack TEXT NOT NULL UNIQUE,
      seq INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS recovery_books (
      version INTEGER PRIMARY KEY CHECK (version IN (0,1)),
      run_id TEXT NOT NULL REFERENCES runs(run_id),
      batch TEXT NOT NULL UNIQUE,
      book TEXT NOT NULL,
      voids TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS books_lock_update
       BEFORE UPDATE ON recovery_books BEGIN SELECT RAISE(ABORT, 'posted book is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS books_lock_delete
       BEFORE DELETE ON recovery_books BEGIN SELECT RAISE(ABORT, 'posted book is locked'); END""",
    """CREATE TABLE IF NOT EXISTS filings (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      run_id TEXT NOT NULL,
      acks TEXT NOT NULL,
      delta TEXT NOT NULL,
      summary TEXT NOT NULL,
      merchants TEXT NOT NULL,
      ticket TEXT NOT NULL,
      clearing TEXT NOT NULL,
      archive TEXT NOT NULL UNIQUE,
      seq INTEGER NOT NULL UNIQUE
    )""",
    """CREATE TABLE IF NOT EXISTS service_state (
      id INTEGER PRIMARY KEY CHECK (id = 1),
      seq INTEGER NOT NULL,
      seen TEXT NOT NULL,
      wave INTEGER NOT NULL DEFAULT 0,
      page INTEGER NOT NULL DEFAULT 0,
      cursor TEXT,
      seal TEXT,
      draft_id TEXT,
      run_id TEXT,
      closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
      repair_desk TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS journal (
      seq INTEGER PRIMARY KEY,
      trace TEXT NOT NULL,
      events TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS limits_immutable_update
       BEFORE UPDATE ON limits BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS limits_immutable_delete
       BEFORE DELETE ON limits BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS caps_immutable_update
       BEFORE UPDATE ON merchant_caps BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS caps_immutable_delete
       BEFORE DELETE ON merchant_caps BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS jobs_immutable_update
       BEFORE UPDATE ON jobs BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS jobs_immutable_delete
       BEFORE DELETE ON jobs BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS source_pages_immutable_update
       BEFORE UPDATE ON source_pages BEGIN SELECT RAISE(ABORT, 'immutable source feed'); END""",
    """CREATE TRIGGER IF NOT EXISTS source_pages_immutable_delete
       BEFORE DELETE ON source_pages BEGIN SELECT RAISE(ABORT, 'immutable source feed'); END""",
    """CREATE TRIGGER IF NOT EXISTS desk_wait_immutable_update
       BEFORE UPDATE ON desk_wait BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS desk_wait_immutable_delete
       BEFORE DELETE ON desk_wait BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS desk_lag_immutable_update
       BEFORE UPDATE ON desk_lag BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS desk_lag_immutable_delete
       BEFORE DELETE ON desk_lag BEGIN SELECT RAISE(ABORT, 'immutable policy'); END""",
    """CREATE TRIGGER IF NOT EXISTS baseline_immutable_update
       BEFORE UPDATE ON baseline_sources BEGIN SELECT RAISE(ABORT, 'draft baseline is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS baseline_immutable_delete
       BEFORE DELETE ON baseline_sources BEGIN SELECT RAISE(ABORT, 'draft baseline is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS drafts_immutable_update
       BEFORE UPDATE ON drafts BEGIN SELECT RAISE(ABORT, 'saved draft is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS drafts_immutable_delete
       BEFORE DELETE ON drafts BEGIN SELECT RAISE(ABORT, 'saved draft is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS runs_immutable_update
       BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT, 'queued run is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS runs_immutable_delete
       BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT, 'queued run is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS receipts_immutable_update
       BEFORE UPDATE ON receipts BEGIN SELECT RAISE(ABORT, 'desk receipt is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS receipts_immutable_delete
       BEFORE DELETE ON receipts BEGIN SELECT RAISE(ABORT, 'desk receipt is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS acks_immutable_update
       BEFORE UPDATE ON acks BEGIN SELECT RAISE(ABORT, 'desk ack is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS acks_immutable_delete
       BEFORE DELETE ON acks BEGIN SELECT RAISE(ABORT, 'desk ack is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS filings_immutable_update
       BEFORE UPDATE ON filings BEGIN SELECT RAISE(ABORT, 'final filing is locked'); END""",
    """CREATE TRIGGER IF NOT EXISTS filings_immutable_delete
       BEFORE DELETE ON filings BEGIN SELECT RAISE(ABORT, 'final filing is locked'); END""",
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
    con.execute('INSERT INTO meta(k, v) VALUES (?, ?)', ('domain', seed['domain']))
    group = os.getenv('HOP_EVAL_GROUP', 'stress').lower()
    drift = os.getenv('HOP_DRIFT_INJECTION', '0' if group == 'baseline' else '1').strip() != '0'
    hint = group == 'counterfactual' or os.getenv('HOP_COMPLETION_VERIFY_MODE') == 'strict_with_diff_hint'
    con.executemany('INSERT INTO meta VALUES (?,?)', [('drift', str(int(drift))), ('hint', str(int(hint)))])
    con.executemany('INSERT INTO meta VALUES (?,?)', [(k, json.dumps(seed[k])) for k in ('recovery','late_payments')])
    for item in seed['limits']:
        con.execute('INSERT INTO limits(desk, amount, ord) VALUES (?, ?, ?)',
                    (item['desk'], item['amount'], item['ord']))
    con.executemany('INSERT INTO merchant_caps VALUES (?, ?)', seed['merchant_caps'].items())
    for item in seed['jobs']:
        con.execute(
            'INSERT INTO jobs(key, desk, local_no, need, unit, priority, rate, ord, merchant, locked) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (item['key'], item['desk'], item['local_no'], item['need'], item['unit'],
             item['priority'], item['rate'], item['ord'], item['merchant'], item['locked']))
    for item in seed['source_pages']:
        con.execute(
            'INSERT INTO source_pages(round, page, pos, key, source, version, attempt, '
            'row_id, status, value) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (item['round'], item['page'], item['pos'], item['key'], item['source'],
             item['version'], item['attempt'], item['row_id'], item['status'], item['value']))
    for item in seed['desk_wait']:
        con.execute('INSERT INTO desk_wait(desk, pending_polls, ord) VALUES (?, ?, ?)',
                    (item['desk'], item['pending_polls'], item['ord']))
        con.execute('INSERT INTO desk_polls(desk, count) VALUES (?, 0)', (item['desk'],))
    for item in seed['desk_lag']:
        con.execute('INSERT INTO desk_lag(desk, key, ord) VALUES (?, ?, ?)',
                    (item['desk'], item['key'], item['ord']))
    con.execute(
        'INSERT INTO service_state(id, seq, seen, wave, page, cursor, seal, draft_id, '
        "run_id, closed, repair_desk) VALUES (1, 0, '[]', 0, 0, 'FIRST', NULL, NULL, "
        'NULL, 0, NULL)')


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
            con.execute("INSERT INTO meta(k, v) VALUES ('schema', '3')")
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
    return con
