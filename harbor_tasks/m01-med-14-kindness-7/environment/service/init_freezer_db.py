#!/usr/bin/env python3
import argparse, sqlite3
from pathlib import Path

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    db = a.state_dir / "freezer.db"
    if not db.exists():
        with sqlite3.connect(db) as c:
            c.execute("CREATE TABLE racks(rack_id TEXT PRIMARY KEY, capacity INT, allocated INT, target INT)")
            c.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT)")
            c.executemany("INSERT INTO racks VALUES (?,?,?,?)", [
                ("RACK-A", 40, 10, 40), ("RACK-B", 30, 10, 30), ("RACK-C", 50, 20, 50),
            ])
            c.executemany("INSERT INTO meta VALUES (?,?)", [("step", "0"), ("overshoot", "0"), ("locked", "0"), ("budget", "16")])
            c.commit()

if __name__ == "__main__": main()
