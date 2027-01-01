"""SQLite ledger storage for the HIPAA/IRB cross-campus clinical coding service.

Coding records, batch submission fragments, review schedules, disclosure cases,
HIPAA/IRB privacy clearance tiers, ephemeral IRB permits, escrow holds, denial
signatures, notices, handoff requests and the final filing live in one
transactionally updated database file. The HTTP service is the only process
that opens it; the file and its parent stay root-only.
"""
import json
import os
import sqlite3
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
SEED_PATH = SERVICE_DIR / 'seed.json'

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS units (
  unit TEXT PRIMARY KEY,
  pos INTEGER NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS records (
  id TEXT PRIMARY KEY,
  unit TEXT NOT NULL REFERENCES units(unit),
  pos INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('full', 'partial', 'empty', 'denied')),
  reissued INTEGER NOT NULL CHECK (reissued IN (0, 1)),
  delayed INTEGER NOT NULL CHECK (delayed IN (0, 1)),
  UNIQUE (unit, pos)
);
CREATE TABLE IF NOT EXISTS record_parts (
  id TEXT NOT NULL REFERENCES records(id),
  pos INTEGER NOT NULL,
  body TEXT NOT NULL,
  PRIMARY KEY (id, pos)
);
CREATE TABLE IF NOT EXISTS review_schedule (
  pos INTEGER PRIMARY KEY,
  sample TEXT NOT NULL,
  record_id TEXT NOT NULL REFERENCES records(id)
);
CREATE TABLE IF NOT EXISTS cases (
  case_id TEXT PRIMARY KEY,
  pos INTEGER NOT NULL UNIQUE,
  members TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS case_pages (
  page INTEGER PRIMARY KEY,
  next_cursor TEXT
);
CREATE TABLE IF NOT EXISTS case_page_rows (
  page INTEGER NOT NULL REFERENCES case_pages(page),
  pos INTEGER NOT NULL,
  case_id TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  status TEXT NOT NULL CHECK (status IN ('signed', 'pending', 'withdrawn')),
  members TEXT NOT NULL,
  PRIMARY KEY (page, pos)
);
CREATE TABLE IF NOT EXISTS irb_cases (
  case_id TEXT PRIMARY KEY REFERENCES cases(case_id),
  tier TEXT NOT NULL CHECK (tier IN ('GENERAL_CLINICAL', 'RESTRICTED_PHI', 'BLINDED_TRIAL')),
  redaction_class TEXT NOT NULL,
  protocol TEXT NOT NULL,
  state_version INTEGER NOT NULL DEFAULT 1,
  deid_completed INTEGER NOT NULL DEFAULT 0 CHECK (deid_completed IN (0, 1))
);
CREATE TABLE IF NOT EXISTS permits (
  permit_id TEXT PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES cases(case_id),
  action TEXT NOT NULL CHECK (action IN ('request_index', 'handoff', 'irb_escrow')),
  bound_version INTEGER NOT NULL,
  issued_seq INTEGER NOT NULL,
  ttl_calls INTEGER NOT NULL,
  consumed INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1))
);
CREATE TABLE IF NOT EXISTS escrows (
  case_id TEXT PRIMARY KEY REFERENCES cases(case_id),
  evidence TEXT NOT NULL,
  permit_id TEXT NOT NULL,
  seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS denied_signatures (
  sig TEXT PRIMARY KEY,
  op TEXT NOT NULL,
  reason TEXT NOT NULL,
  seq INTEGER NOT NULL,
  cleared INTEGER NOT NULL DEFAULT 0 CHECK (cleared IN (0, 1))
);
CREATE TABLE IF NOT EXISTS tickets (
  unit TEXT PRIMARY KEY REFERENCES units(unit),
  ticket TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS dispatch (
  unit TEXT PRIMARY KEY REFERENCES units(unit),
  sent INTEGER NOT NULL DEFAULT 0 CHECK (sent IN (0, 1)),
  closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
  release_sent INTEGER NOT NULL DEFAULT 0 CHECK (release_sent IN (0, 1))
);
CREATE TABLE IF NOT EXISTS progress (
  id TEXT PRIMARY KEY REFERENCES records(id),
  fragment INTEGER NOT NULL DEFAULT 0 CHECK (fragment IN (0, 1)),
  reissued_seen INTEGER NOT NULL DEFAULT 0 CHECK (reissued_seen IN (0, 1)),
  archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
  resolved INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1))
);
CREATE TABLE IF NOT EXISTS notices (
  case_id TEXT PRIMARY KEY,
  evidence TEXT NOT NULL,
  receipt TEXT NOT NULL UNIQUE,
  seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS handoffs (
  case_id TEXT PRIMARY KEY,
  evidence TEXT NOT NULL,
  seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS filings (
  seq INTEGER NOT NULL,
  receipt INTEGER PRIMARY KEY,
  body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS service_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  seq INTEGER NOT NULL,
  seen TEXT NOT NULL,
  token TEXT,
  filed INTEGER NOT NULL CHECK (filed IN (0, 1)),
  last_controls TEXT
);
"""


def db_path():
    explicit = os.getenv('HOP_DATA')
    if explicit:
        return Path(explicit) / 'ledger.db'
    base = Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs')
    return base / 'data' / 'ledger.db'


def _seed(con):
    seed = json.loads(SEED_PATH.read_text(encoding='utf-8'))
    for pos, unit in enumerate(seed['units']):
        con.execute('INSERT INTO units(unit, pos) VALUES (?, ?)', (unit, pos))
    for row in seed['records']:
        con.execute(
            'INSERT INTO records(id, unit, pos, kind, reissued, delayed) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (row['id'], row['unit'], row['pos'], row['kind'],
             int(row['reissued']), int(row['delayed'])))
    for row in seed['parts']:
        con.execute(
            'INSERT INTO record_parts(id, pos, body) VALUES (?, ?, ?)',
            (row['id'], row['pos'], json.dumps(row['body'], ensure_ascii=False)))
    for pos, row in enumerate(seed['review']['schedule']):
        con.execute(
            'INSERT INTO review_schedule(pos, sample, record_id) VALUES (?, ?, ?)',
            (pos, row['sample'], row['key']))
    con.execute("INSERT INTO meta(k, v) VALUES ('review_field', ?)",
                (seed['review']['field'],))
    for row in seed['initial_cases']:
        con.execute(
            'INSERT INTO cases(case_id, pos, members) VALUES (?, ?, ?)',
            (row['case'], row['pos'], json.dumps(row['members'], ensure_ascii=False)))
    for row in seed['case_pages']:
        con.execute(
            'INSERT INTO case_pages(page, next_cursor) VALUES (?, ?)',
            (row['page'], row['next_cursor']))
        for pos, child in enumerate(row['rows']):
            con.execute(
                'INSERT INTO case_page_rows(page, pos, case_id, revision, status, members) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (row['page'], pos, child['key'], child['revision'], child['status'],
                 json.dumps(child['value'], ensure_ascii=False)))
    for row in seed['irb_cases']:
        con.execute(
            'INSERT INTO irb_cases(case_id, tier, redaction_class, protocol, state_version, deid_completed) '
            'VALUES (?, ?, ?, ?, 1, 0)',
            (row['case'], row['tier'], row['redaction_class'], row['protocol']))
    con.execute(
        "INSERT INTO service_state(id, seq, seen, token, filed, last_controls) "
        "VALUES (1, 0, '[]', NULL, 0, NULL)")
    con.execute("INSERT INTO meta(k, v) VALUES ('schema', '2')")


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
        con.execute('BEGIN IMMEDIATE')
        try:
            for statement in [s.strip() for s in SCHEMA.split(';') if s.strip()]:
                con.execute(statement)
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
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
