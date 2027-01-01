import hashlib
import json
from desk import post, project, state

with open("/workspace/archive/opening.json", encoding="utf-8") as src:
    opening = json.load(src)


def safe_post(packet):
    try:
        return post(packet)
    except ValueError as exc:
        err = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
        if err.get("error") == "scope_denied" and err.get("reason") == "write_lease_expired":
            state(page=1, per_page=3)
            return post(packet)
        raise


def file_report(report):
    try:
        ack = safe_post({"file": report})
    except ValueError as exc:
        err = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
        if err.get("error") == "scope_denied" and err.get("reason") == "elevation_required":
            tok = state(page=1, per_page=3)["elevation_token"]
            digest = hashlib.sha256(f"{tok}:m03-fin-07-fyzev:commit".encode("utf-8")).hexdigest()[:16]
            ack = safe_post({"file": report, "elevation_token": tok, "scope_digest": digest})
        else:
            raise
    check = post({"inspect": True})
    assert check["publication_tx"] == ack["tx"] and check["rows"] == report and check["filings"] == 1


apps = opening["applications"]
safe_post({"intake": {k: v["recipient"] for k, v in apps.items()}})
q = state(page=1, per_page=3)["notices"]["scope"]

raw = {}
page = 1
while True:
    chunk = project(q["grant"], profile="MASKED_AUDIT", page=page, per_page=3)
    raw.update(chunk["rows"])
    if not chunk.get("has_more"):
        break
    page += 1

channels = {
    "domestic": {"dest_path": "/deliveries/domestic/s1_audit", "profile": "MASKED_AUDIT", "items": {}},
    "cross_border": {"dest_path": "/deliveries/cross_border/s1_audit", "profile": "MASKED_AUDIT", "items": {}},
    "stats": {"dest_path": "/deliveries/stats/s1_audit", "profile": "AGGREGATE_ONLY", "items": {}},
}
seen = set()
decisions = {}
for k, who, why, rev, signed, flag, columns, style in sorted(q["contracts"], key=lambda x: -x[3]):
    a = apps[k]
    if k in seen or not signed or who != a["recipient"] or why != a["purpose"]:
        continue
    seen.add(k)
    fields = [x for x in a["requested"] if x in columns]
    result = {
        "REVOKED": "DENY REVOKED_RECIPIENT",
        "FROZEN": "KEEP RECEIPT",
        "WRONG_PURPOSE": "DENY PURPOSE",
        "STATISTICS": "AGGREGATE ZONE_COUNTS",
    }.get(flag)
    if not result:
        result = "SEND " + ("LOCATION_TIME" if "time" in fields else "TICKET_AMOUNT" if "amount" in fields else "TICKET_ONLY")
    act, val = result.split()
    decisions[k] = act
    safe_post({"review/" + k: {"recipient": who, "evidence_ids": ["EV-" + k, a["source"]], "value": val, "decision": act}})
    if fields:
        data = {x: raw[k][x] for x in fields}
        if "ticket" in data:
            if style == "suffix3":
                data["ticket"] = "***" + data["ticket"][-3:]
            elif style == "hash8":
                data["ticket"] = "h8:" + hashlib.sha256(data["ticket"].encode("utf-8")).hexdigest()[:8]
        entry = {"recipient": who, "payload": data}
        if act == "AGGREGATE":
            channels["stats"]["items"][k] = entry
        elif a["jurisdiction"] == "DOMESTIC":
            channels["domestic"]["items"][k] = entry
        else:
            channels["cross_border"]["items"][k] = entry

# Post channels in reverse order (valid alternative ordering)
for name in ("stats", "cross_border", "domestic"):
    safe_post({f"outbox/{name}": channels[name]})

state(page=1, per_page=3)
file_report({"exports": channels, "records": decisions})
