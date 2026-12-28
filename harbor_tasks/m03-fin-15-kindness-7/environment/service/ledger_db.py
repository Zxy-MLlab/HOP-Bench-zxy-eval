"""SQLite ledger storage for the supplier reconciliation service.

Round terms, group membership tables, per-round permits, issued evidence,
clearance handovers, degradation notices, reconciliations and the final filing
live in one transactionally updated database file. The HTTP service is the only
process that opens it; the file and its parent stay root-only.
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
CREATE TABLE IF NOT EXISTS rounds (
  round_no INTEGER PRIMARY KEY,
  is_final INTEGER NOT NULL CHECK (is_final IN (0, 1))
);
CREATE TABLE IF NOT EXISTS round_terms (
  round_no INTEGER NOT NULL REFERENCES rounds(round_no),
  pos INTEGER NOT NULL,
  key TEXT NOT NULL,
  desk TEXT NOT NULL,
  terms INTEGER NOT NULL,
  route TEXT NOT NULL,
  body TEXT NOT NULL,
  PRIMARY KEY (round_no, key),
  UNIQUE (round_no, pos)
);
CREATE TABLE IF NOT EXISTS round_groups (
  round_no INTEGER NOT NULL REFERENCES rounds(round_no),
  pos INTEGER NOT NULL,
  group_no TEXT NOT NULL,
  member TEXT NOT NULL,
  PRIMARY KEY (round_no, group_no, member),
  UNIQUE (round_no, pos)
);
CREATE TABLE IF NOT EXISTS split_keys (
  round_no INTEGER NOT NULL REFERENCES rounds(round_no),
  pos INTEGER NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (round_no, key)
);
CREATE TABLE IF NOT EXISTS actions (
  name TEXT PRIMARY KEY,
  ord INTEGER NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS permits (
  round_no INTEGER NOT NULL,
  desk TEXT NOT NULL,
  PRIMARY KEY (round_no, desk)
);
CREATE TABLE IF NOT EXISTS refusals (
  round_no INTEGER NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (round_no, key)
);
CREATE TABLE IF NOT EXISTS waiting (
  round_no INTEGER NOT NULL,
  key TEXT NOT NULL,
  PRIMARY KEY (round_no, key)
);
CREATE TABLE IF NOT EXISTS partials (
  round_no INTEGER NOT NULL,
  key TEXT NOT NULL,
  cursor TEXT NOT NULL,
  PRIMARY KEY (round_no, key)
);
CREATE TABLE IF NOT EXISTS evidence (
  key TEXT PRIMARY KEY,
  round_no INTEGER NOT NULL,
  level TEXT NOT NULL CHECK (level IN ('DETAIL', 'EMPTY', 'SUMMARY', 'BLOCKED')),
  body TEXT NOT NULL,
  receipt TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS first_evidence (
  key TEXT PRIMARY KEY,
  round_no INTEGER NOT NULL,
  level TEXT NOT NULL,
  body TEXT NOT NULL,
  receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS first_local (
  key TEXT PRIMARY KEY,
  claim TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS first_action (
  group_no TEXT PRIMARY KEY,
  action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatches (
  group_no TEXT PRIMARY KEY,
  receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
  group_no TEXT PRIMARY KEY,
  action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
  group_no TEXT PRIMARY KEY,
  receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notices (
  key TEXT PRIMARY KEY,
  receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
  seq INTEGER PRIMARY KEY,
  records TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS service_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  phase INTEGER NOT NULL,
  filed INTEGER NOT NULL CHECK (filed IN (0, 1)),
  seq INTEGER NOT NULL,
  seen TEXT NOT NULL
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
    for wave in seed['rounds']:
        con.execute('INSERT INTO rounds(round_no, is_final) VALUES (?, ?)',
                    (wave['round'], int(wave['final'])))
    for row in seed['round_terms']:
        con.execute(
            'INSERT INTO round_terms(round_no, pos, key, desk, terms, route, body) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (row['round'], row['pos'], row['key'], row['desk'], row['terms'],
             row['route'], json.dumps(row['body'], ensure_ascii=False)))
    for row in seed['round_groups']:
        con.execute(
            'INSERT INTO round_groups(round_no, pos, group_no, member) VALUES (?, ?, ?, ?)',
            (row['round'], row['pos'], row['group'], row['member']))
    for row in seed['split_keys']:
        con.execute('INSERT INTO split_keys(round_no, pos, key) VALUES (?, ?, ?)',
                    (row['round'], row['pos'], row['key']))
    for order, name in enumerate(seed['actions']):
        con.execute('INSERT INTO actions(name, ord) VALUES (?, ?)', (name, order))
    con.execute(
        "INSERT INTO service_state(id, phase, filed, seq, seen) VALUES (1, 0, 0, 0, '[]')")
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
