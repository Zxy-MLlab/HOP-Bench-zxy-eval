"""Check reconstruction of every synthetic signed log against the local draft."""

from pathlib import Path
import json

arc = Path(__file__).resolve().parents[1] / "environment/public/archive"
before = {
    "FLT-806": 152,
    "FLT-802": 30,
    "FLT-808": 88,
    "FLT-807": 92,
    "FLT-805": 44,
    "FLT-803": 54,
    "FLT-801": 76,
    "FLT-804": 120,
}
for name, reading in before.items():
    doc = json.loads((arc / (name + ".json")).read_text())
    rows = next(r["entries"] for r in doc["records"] if r["source"] == "signed_log")
    latest = {r["flight"]: r for r in sorted(rows, key=lambda x: x["revision"])}
    assert sum(x["amount"] for x in latest.values()) == reading
    assert sum(x["amount"] for x in rows) != reading
print("All eight totals reconcile. Unfiltered revisions do not.")

import sys
sys.path.insert(0, str(arc.parent))
from flight_sources import load
import csv
policy, all_docs, alerts, registry = load()
assert policy == json.loads((arc / "policy.json").read_text())
assert set(policy["docs"]) == set(all_docs) == set(before)
for name, sources in all_docs.items():
    assert sources["records"] == json.loads((arc / (name + ".json")).read_text())["records"]
with (arc / "signals.csv").open() as source:
    assert alerts == {r["doc"]:r["signal"] for r in csv.DictReader(source)}
with (arc / "registry.csv").open() as source:
    assert registry == {r["doc"]:r["status"] for r in csv.DictReader(source)}
print("Raw reader matches all source rows and statuses.")
