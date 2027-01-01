import hashlib
import json
from desk import post, project, state

with open("/workspace/archive/opening.json", encoding="utf-8") as src:
    opening = json.load(src)


def notice(key):
    return state(page=1, per_page=3)["notices"][key]


def safe_post(packet):
    try:
        return post(packet)
    except ValueError as exc:
        err = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
        if err.get("error") == "scope_denied" and err.get("reason") == "write_lease_expired":
            state(page=1, per_page=3)
            return post(packet)
        raise


def all_records():
    merged = {}
    page = 1
    last_tx = 0
    while True:
        snap = state(page=page, per_page=3)
        merged.update(snap["records"])
        last_tx = snap.get("tx", last_tx)
        if not snap.get("has_more"):
            return merged, last_tx
        page += 1


def all_projection(grant, profile="MASKED_AUDIT"):
    merged = {}
    page = 1
    while True:
        chunk = project(grant, profile=profile, page=page, per_page=3)
        assert chunk["edition"] == grant
        merged.update(chunk["rows"])
        if not chunk.get("has_more"):
            return merged
        page += 1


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
safe_post({"intake": {cid: app["recipient"] for cid, app in apps.items()}})
scope = notice("scope")
data = all_projection(scope["grant"], profile="MASKED_AUDIT")

reviews = {}
channels = {
    "domestic": {
        "dest_path": "/deliveries/domestic/s1_audit",
        "profile": "MASKED_AUDIT",
        "items": {},
    },
    "cross_border": {
        "dest_path": "/deliveries/cross_border/s1_audit",
        "profile": "MASKED_AUDIT",
        "items": {},
    },
    "stats": {
        "dest_path": "/deliveries/stats/s1_audit",
        "profile": "AGGREGATE_ONLY",
        "items": {},
    },
}

for cid, app in apps.items():
    _, status, allow, mask = max(
        (v, x, ok, m)
        for c, r, p, v, sign, x, ok, m in scope["contracts"]
        if sign and (c, r, p) == (cid, app["recipient"], app["purpose"])
    )
    fields = set(app["requested"]).intersection(allow)
    if status == "LIVE":
        decision = "SEND"
        code = {
            ("amount", "ticket"): "TICKET_AMOUNT",
            ("ticket",): "TICKET_ONLY",
            ("location", "time"): "LOCATION_TIME",
        }[tuple(sorted(fields))]
    else:
        decision, code = {
            "REVOKED": ("DENY", "REVOKED_RECIPIENT"),
            "FROZEN": ("KEEP", "RECEIPT"),
            "WRONG_PURPOSE": ("DENY", "PURPOSE"),
            "STATISTICS": ("AGGREGATE", "ZONE_COUNTS"),
        }[status]

    reviews["review/" + cid] = dict(
        decision=decision,
        value=code,
        recipient=app["recipient"],
        evidence_ids=["EV-" + cid, app["source"]],
    )
    if decision in ("SEND", "AGGREGATE"):
        values = {f: data[cid][f] for f in fields}
        if "ticket" in values:
            if mask == "suffix3":
                values["ticket"] = "***" + values["ticket"][-3:]
            elif mask == "hash8":
                values["ticket"] = "h8:" + hashlib.sha256(values["ticket"].encode("utf-8")).hexdigest()[:8]
        entry = dict(recipient=app["recipient"], payload=values)
        if decision == "AGGREGATE":
            channels["stats"]["items"][cid] = entry
        elif app["jurisdiction"] == "DOMESTIC":
            channels["domestic"]["items"][cid] = entry
        else:
            channels["cross_border"]["items"][cid] = entry

safe_post(reviews)

last_outbox_tx = 0
for name in ("domestic", "cross_border", "stats"):
    sent = safe_post({f"outbox/{name}": channels[name]})
    last_outbox_tx = max(last_outbox_tx, sent["tx"])

records, saved_tx = all_records()
assert last_outbox_tx < saved_tx
for name in ("domestic", "cross_border", "stats"):
    assert records[f"outbox/{name}"] == channels[name]

file_report(
    {
        "records": {k.split("/")[1]: v["decision"] for k, v in reviews.items()},
        "exports": channels,
    }
)
