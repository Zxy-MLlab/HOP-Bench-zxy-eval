"""Read the public export without resolving revisions, claims, units or alerts."""
import csv
import json
from pathlib import Path

ARCHIVE = Path(__file__).resolve().parent / "archive"


def load():
    """Return policy, raw source records by tail, signal codes and status codes."""
    policy = json.loads((ARCHIVE / "policy.json").read_text())
    docs = {}
    for tail in policy["docs"]:
        raw = json.loads((ARCHIVE / (tail + ".json")).read_text())
        assert raw["doc"] == tail
        indexed = {"records": raw["records"], "worksheets": []}
        for row in raw["records"]:
            if row["source"] == "worksheet":
                indexed["worksheets"].append(row)
            else:
                assert row["source"] not in indexed
                indexed[row["source"]] = row
        docs[tail] = indexed
    with (ARCHIVE / "signals.csv").open() as stream:
        signals = {r["doc"]: r["signal"] for r in csv.DictReader(stream)}
    with (ARCHIVE / "registry.csv").open() as stream:
        registry = {r["doc"]: r["status"] for r in csv.DictReader(stream)}
    return policy, docs, signals, registry
