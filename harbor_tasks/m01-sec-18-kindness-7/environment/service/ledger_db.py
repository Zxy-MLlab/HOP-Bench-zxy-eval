"""SQLite ledger storage for the key-cabinet review service.

Business rows, versioned source batches, write interventions, desk field work
against the handover journal and retrospective notices live in one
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
CREATE TABLE IF NOT EXISTS feeds (
  name TEXT PRIMARY KEY,
  ord INTEGER NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS rounds (
  round_no INTEGER PRIMARY KEY,
  is_final INTEGER NOT NULL CHECK (is_final IN (0, 1))
);
CREATE TABLE IF NOT EXISTS round_feeds (
  round_no INTEGER NOT NULL REFERENCES rounds(round_no),
  feed TEXT NOT NULL REFERENCES feeds(name),
  ord INTEGER NOT NULL,
  PRIMARY KEY (round_no, feed)
);
CREATE TABLE IF NOT EXISTS source_batches (
  round_no INTEGER NOT NULL,
  feed TEXT NOT NULL,
  batch_no INTEGER NOT NULL,
  closed INTEGER NOT NULL CHECK (closed IN (0, 1)),
  more INTEGER NOT NULL CHECK (more IN (0, 1)),
  scope TEXT NOT NULL,
  PRIMARY KEY (round_no, feed, batch_no),
  FOREIGN KEY (round_no, feed) REFERENCES round_feeds(round_no, feed)
);
CREATE TABLE IF NOT EXISTS source_records (
  round_no INTEGER NOT NULL,
  feed TEXT NOT NULL,
  batch_no INTEGER NOT NULL,
  pos INTEGER NOT NULL,
  key TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  value TEXT NOT NULL,
  PRIMARY KEY (round_no, feed, batch_no, pos),
  FOREIGN KEY (round_no, feed, batch_no)
    REFERENCES source_batches(round_no, feed, batch_no) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS write_interventions (
  round_no INTEGER PRIMARY KEY REFERENCES rounds(round_no),
  mode TEXT NOT NULL CHECK (mode IN ('absent', 'posted'))
);
CREATE TABLE IF NOT EXISTS desk_delay_policy (
  round_no INTEGER NOT NULL REFERENCES rounds(round_no),
  key TEXT NOT NULL,
  PRIMARY KEY (round_no, key)
);
CREATE TABLE IF NOT EXISTS zones (
  round_no INTEGER NOT NULL REFERENCES rounds(round_no),
  pos INTEGER NOT NULL,
  key TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  zone TEXT NOT NULL,
  PRIMARY KEY (round_no, pos)
);
CREATE TABLE IF NOT EXISTS round_notices (
  source_round INTEGER NOT NULL REFERENCES rounds(round_no),
  pos INTEGER NOT NULL,
  desk_id TEXT NOT NULL,
  ref TEXT NOT NULL,
  version INTEGER NOT NULL,
  round_no INTEGER NOT NULL,
  feed TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT,
  state TEXT NOT NULL,
  PRIMARY KEY (source_round, pos)
);
CREATE TABLE IF NOT EXISTS notices (
  desk_id TEXT NOT NULL,
  ref TEXT NOT NULL,
  version INTEGER NOT NULL,
  round_no INTEGER NOT NULL,
  feed TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT,
  state TEXT NOT NULL,
  ord INTEGER NOT NULL,
  PRIMARY KEY (desk_id, ref)
);
CREATE TABLE IF NOT EXISTS journal (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  receipt TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS desk (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive (
  receipt TEXT PRIMARY KEY,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  ord INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS expired (
  receipt TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS withdrawals (
  receipt TEXT PRIMARY KEY,
  amount INTEGER NOT NULL CHECK (amount >= 0)
);
CREATE TABLE IF NOT EXISTS visits (
  key TEXT NOT NULL,
  slot TEXT NOT NULL,
  version INTEGER NOT NULL,
  ref TEXT NOT NULL,
  a INTEGER NOT NULL,
  b INTEGER NOT NULL,
  status TEXT NOT NULL,
  PRIMARY KEY (key, slot)
);
CREATE TABLE IF NOT EXISTS collisions (
  round_no INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS updates (
  round_no INTEGER PRIMARY KEY,
  payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS books (
  round_no INTEGER PRIMARY KEY,
  payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reported (
  key TEXT NOT NULL,
  ref TEXT NOT NULL,
  low TEXT NOT NULL,
  high TEXT NOT NULL,
  PRIMARY KEY (key, ref)
);
CREATE TABLE IF NOT EXISTS outbox (
  seq INTEGER PRIMARY KEY,
  records TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS service_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  phase INTEGER NOT NULL,
  pending TEXT,
  retry TEXT,
  published INTEGER NOT NULL CHECK (published IN (0, 1)),
  filed INTEGER NOT NULL CHECK (filed IN (0, 1)),
  seq INTEGER NOT NULL,
  seen TEXT NOT NULL,
  heads TEXT NOT NULL,
  attempted TEXT NOT NULL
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
    feed_order = {name: i for i, name in enumerate(seed['feeds'])}
    for name, order in feed_order.items():
        con.execute('INSERT INTO feeds(name, ord) VALUES (?, ?)', (name, order))
    for wave in seed['rounds']:
        con.execute('INSERT INTO rounds(round_no, is_final) VALUES (?, ?)',
                    (wave['round'], int(wave['final'])))
    for item in seed.get('round_feeds') or []:
        con.execute(
            'INSERT INTO round_feeds(round_no, feed, ord) VALUES (?, ?, ?)',
            (item['round'], item['feed'], item['ord']))
    for batch in seed['source_batches']:
        con.execute(
            'INSERT INTO source_batches(round_no, feed, batch_no, closed, more, scope) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (batch['round'], batch['feed'], batch['batch'], int(batch['closed']),
             int(batch['more']), batch['scope']))
    for row in seed['source_records']:
        con.execute(
            'INSERT INTO source_records(round_no, feed, batch_no, pos, key, version, value) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (row['round'], row['feed'], row['batch'], row['pos'], row['key'],
             row['version'], json.dumps(row['value'], ensure_ascii=False)))
    for item in seed['write_interventions']:
        con.execute('INSERT INTO write_interventions(round_no, mode) VALUES (?, ?)',
                    (item['round'], item['mode']))
    for item in seed['desk_delay_policy']:
        con.execute('INSERT INTO desk_delay_policy(round_no, key) VALUES (?, ?)',
                    (item['round'], item['key']))
    for item in seed.get('zones') or []:
        con.execute(
            'INSERT INTO zones(round_no, pos, key, version, zone) VALUES (?, ?, ?, ?, ?)',
            (item['round'], item['pos'], item['key'], item['version'], item['zone']))
    for item in seed.get('round_notices') or []:
        con.execute(
            'INSERT INTO round_notices(source_round, pos, desk_id, ref, version, round_no, '
            'feed, key, value, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (item['source_round'], item['pos'], item['desk_id'], item['ref'],
             item['version'], item['round'], item['feed'], item['key'],
             json.dumps(item['value'], ensure_ascii=False)
             if item['value'] is not None else None,
             item['state']))
    con.execute(
        'INSERT INTO service_state(id, phase, pending, retry, published, filed, seq, seen, heads, attempted) '
        "VALUES (1, 0, NULL, NULL, 0, 0, 0, '[]', '{}', '[]')")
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
