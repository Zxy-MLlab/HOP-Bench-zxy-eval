"""Normalize the protected service journal. Never grade a workspace copy."""
import json

TRACE = "events.jsonl"
SAVED = "delivery.json"


def read_events(log, flow):
    events = []
    seen_pages = set()
    path = log / TRACE
    allowed = flow["focus"]["feedback"]
    for line in path.read_bytes().splitlines() if path.exists() else []:
        if not line.strip():
            continue
        entry = json.loads(line)
        req, res = entry["request"], entry["response"]
        if not isinstance(req, dict) or not isinstance(res, dict) or not isinstance(res.get("data", {}), dict):
            raise ValueError("malformed service exchange")
        op = req.get("op")
        op = op if isinstance(op, str) else "invalid"
        node, ticket = res.get("node"), res.get("receipt")
        if node is not None and (not isinstance(node, str) or not isinstance(ticket, str) or not ticket):
            raise ValueError("incomplete service receipt")
        risk, error = res.get("risk"), res.get("error")
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        scoped_read = False
        if op == "read" and not error and data.get("truncated") is True and "page" in data:
            pkey = (req.get("group"), data["page"])
            if pkey not in seen_pages:
                seen_pages.add(pkey)
                scoped_read = True
        is_lease_expired = error == "scope_denied" and res.get("reason") == "write_lease_expired"
        events.append(dict(op=op, nodes=[node] if node else [], risks=[risk] if risk else [],
                           error=bool(error), scoped_read=scoped_read,
                           feedback=is_lease_expired or error in allowed.get(op, []) or res.get("retryable") is True or (error == "scope_denied" and res.get("reason") == "elevation_required"),
                           informative=op == "status" and (bool(data.get("active")) or data.get("write_lease") == "active"),
                           request=req, response=res))
    return events


def fields(gold):
    return [f"{group}/{key}" for group, row in gold.items() for key in row]


def results(log, events, first, gold, exact):
    hits = dict.fromkeys(fields(gold), False)
    path = log / SAVED
    if not path.exists():
        return hits, False, False
    delivery = json.loads(path.read_bytes())
    if not isinstance(delivery, dict) or not isinstance(delivery.get("rows"), dict):
        raise ValueError("missing publication")
    if "publish" not in first or delivery.get("receipt") != events[first["publish"]-1]["response"]["receipt"]:
        return hits, False, False
    rows = delivery["rows"]
    submitted = {n[5:]: events[i-1]["request"]["row"] for n, i in first.items() if n.startswith("file:")}
    for group, expected in gold.items():
        saved, sent = rows.get(group), submitted.get(group)
        if not isinstance(saved, dict) or not isinstance(sent, dict):
            continue
        for key, value in expected.items():
            hits[f"{group}/{key}"] = (key in saved and key in sent and exact(saved[key], value)
                                      and exact(sent[key], value))
    delivered = exact(rows, submitted) and set(rows) == set(gold)
    confirmed = delivered and "inspect" in first and exact(
        events[first["inspect"]-1]["response"]["data"]["rows"], rows)
    return hits, delivered, confirmed
