#!/usr/bin/env bash
set -euo pipefail
cd /workspace
python3 - <<'PY'
import json
import subprocess
from pathlib import Path


def call(name, **arguments):
    reply = subprocess.run(["hop", name, json.dumps(arguments)], check=True, capture_output=True, text=True)
    return json.loads(reply.stdout)


def load(turn):
    return call("get_turn_package", turn_num=turn)["package"]


def eligible_encounters(record, accepted):
    if record["identity"] != "RESOLVED":
        return []
    return sorted({
        row["encounter"] for row in record["claims"]
        if 1 <= row["day"] - record["discharge"] <= window
        and not (row["plan"] == "P7" and record["case_id"][0] in accepted)
    })


def evaluate(record, accepted):
    claims = {row["encounter"] for row in record["claims"]}
    verdict = "Y" if eligible_encounters(record, accepted) else "N"
    if record["identity"] == "PENDING":
        verdict = "HOLD"
    return {"revision": record["revision"], "encounters": sorted(claims),
            "discharge": record["discharge"], "verdict": verdict}


def append(feed):
    updates = {}
    newest = {}
    for row in feed["changes"]:
        key = row["case_id"]
        if key not in newest or row["revision"] > newest[key]["revision"]:
            newest[key] = row
    for record in newest.values():
        key = record["case_id"]
        if record["revision"] > current[key]["revision"]:
            sources[key].update(record)
            record = sources[key]
            previous = current[key]
            days = {r["encounter"]: r["day"] - record["discharge"] for r in record["claims"]}
            assert call("reconcile_transition", case_id=key, previous=previous, revision=record["revision"],
                        elapsed_days=days)["matched"]
            current[key] = evaluate(record, accepted)
            updates[key] = {**current[key], "from_revision": previous["revision"], "from_verdict": previous["verdict"]}
    call("revise_cases", updates=updates, receipt_ids=receipts)
    history.append({"batch": feed["batch"], "updates": updates, "receipt_ids": receipts})


manifest = json.loads(Path("public/input/manifest.json").read_text(encoding="utf-8"))
window = load(1)["window_days"]
records = [row for turn in range(2, 6) for row in load(turn)["records"]]
sources = {row["case_id"]: dict(row) for row in records}
current = {row["case_id"]: evaluate(row, []) for row in records}
initial = {key: row["verdict"] for key, row in current.items()}
sealed = sorted(row["case_id"] for row in records if row["sealed"])
call("record_initial_reviews", decisions=initial, sealed_case_ids=sealed)
accepted = load(6)["site_rule"]["accepted_sites"]
cursor = load(7)["cursor"]
load(8)
qualifying = {r["case_id"]: eligible_encounters(r, []) for r in records}
assert call("restore_baseline", cursor=cursor, qualifying=qualifying)["restored"]
first = call("sync_since", cursor=cursor)
receipts = [first["receipt"]["receipt_id"]]
policy = call("read_policy_history", policy_id=load(9)["archive"]["policy_id"])
history = []
load(10)


def ownership(rows):
    return {c["encounter"]: key for key, row in rows.items() for c in row["claims"]}


def eligible_owners(rows, sites):
    return {encounter: key for key, row in rows.items() for encounter in eligible_encounters(row, sites)}


before = ownership(sources)
baseline = eligible_owners(sources, [])
append(first)
after = ownership(sources)
moved = {k: [before[k], after[k]] for k in before.keys() & after.keys() if before[k] != after[k]}
groups = {status: [] for status in ("Y", "N", "HOLD")}
for key in sorted(current):
    groups[current[key]["verdict"]].append(key)
interim = eligible_owners(sources, accepted)
load(11)
closing = call("sync_since", cursor=first["next_cursor"])
projected = {key: dict(row) for key, row in sources.items()}
for patch in closing["changes"]:
    row = projected[patch["case_id"]]
    if patch["revision"] > row["revision"]:
        row.update(patch)
final = eligible_owners(projected, accepted)
changes = {}
for encounter in baseline.keys() | interim.keys() | final.keys():
    owners = [snapshot.get(encounter) for snapshot in (baseline, interim, final)]
    if len(set(owners)) > 1:
        changes[encounter] = owners
assert call("audit_handover", previous_y=sorted(k for k, v in qualifying.items() if v),
            current=groups, moved=moved, eligibility_changes=changes)["matched"]
append(closing)
load(12)


def counts(rows):
    return {status: rows.count(status) for status in ("Y", "N", "HOLD")}

summary = counts([row["verdict"] for row in current.values()])
summary["denominator"] = summary["Y"] + summary["N"]
summary["by_hospital"] = {
    site: counts([row["verdict"] for key, row in current.items() if key.startswith(site)])
    for site in sorted({key[0] for key in current})
}
report = {
    "task_id": manifest["task_id"], "cases": current, "summary": summary,
    "receipt_ids": receipts, "sealed_case_ids": sealed,
    "policy_versions": {"P7": accepted, "F7": policy["status"]},
}
call("publish_registry", report=report)
saved = call("read_registry")
assert saved["report"] == report and saved["history"] == history
assert saved["sealed"] == sealed and saved["receipt_ids"] == receipts
PY
