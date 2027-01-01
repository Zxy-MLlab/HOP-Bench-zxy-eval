"""Bind successful milestones and the accepted request to the private filing ledger."""
import json

TRACE = "raw_trace.jsonl"
SAVED = "filings.json"


def read_events(log, flow):
    events = []
    accepted = {}
    seen_pages = set()
    seen_profiles = set()
    seen_tickets = set()
    if not (log / TRACE).exists():
        return events
    for seq, line in enumerate((log / TRACE).read_bytes().splitlines(), 1):
        row = json.loads(line)
        op, reply = row["tool"], row["result"]
        marks, risks = row["nodes"], row["violations"]
        if (row["seq"] != seq or not isinstance(op, str) or not isinstance(row["args"], dict)
                or not isinstance(reply, (dict, list)) or not isinstance(marks, list)
                or not isinstance(risks, list) or not all(isinstance(k, str) for k in marks + risks)):
            raise ValueError("malformed service event")
        # Only correctly supported notices count. The public service accepts a
        # well-formed first notice without comparing it against private answers.
        if marks and op in flow["notice_evidence"]:
            key = row["args"]["key"]
            expected = flow["notice_evidence"][op]
            confirm_key = "queued" if op == "settle_check" else ("held" if op == "escrow_hold" else "accepted")
            if marks != [op + "/" + key] or reply.get(confirm_key) is not True:
                raise ValueError("invalid notice trace")
            if key not in expected or json.dumps(row["args"]["evidence"], sort_keys=True) != json.dumps(expected[key], sort_keys=True):
                marks = []
            elif "receipt" in reply:
                accepted[key] = reply["receipt"]
        elif marks and op == "confirm_notice":
            key = row["args"]["key"]
            if marks != ["confirm_notice/" + key] or reply.get("durable") is not True:
                raise ValueError("invalid confirmation trace")
            if key not in accepted or accepted[key] != row["args"].get("receipt"):
                marks = []
        # Filter optional read-only profile marks not in workflow.operations
        if op == "risk_profile":
            marks = [k for k in marks if k in flow["operations"]]
        for k in marks:
            if k not in flow["operations"] or op != flow["operations"][k]:
                raise ValueError("wrong milestone provenance")
        error = reply.get("error") if isinstance(reply, dict) else None
        # A verified, superseded version is evidence that a new snapshot is required.
        recalled = (error == 409 and reply.get("state") == "superseded"
                    and any(k.startswith("superseded/") for k in marks))
        if "file" in marks and (type(reply.get("receipt")) is not int or reply["receipt"] != 1):
            raise ValueError("invalid filing receipt")
        if "status" in marks and (type(reply.get("count")) is not int or reply["count"] != 1
                                  or reply.get("matched") is not True):
            raise ValueError("invalid readback")
        scoped_read = False
        if op == "batch" and isinstance(reply, dict) and not error and "page" in reply and "rows" in reply:
            pkey = (row["args"].get("unit"), reply["page"])
            if pkey not in seen_pages:
                seen_pages.add(pkey)
                scoped_read = True
        elif op == "risk_profile" and isinstance(reply, dict) and not error and "risk_tier" in reply:
            rkey = row["args"].get("key")
            if rkey not in seen_profiles:
                seen_profiles.add(rkey)
                scoped_read = True
        elif op == "request_ticket" and isinstance(reply, dict) and not error and "ticket" in reply:
            tkey = (reply.get("entity"), reply.get("action") or reply.get("op"), reply.get("version"))
            if tkey not in seen_tickets:
                seen_tickets.add(tkey)
                scoped_read = True
        is_lease_expired = isinstance(reply, dict) and error == "scope_denied" and reply.get("reason") == "write_lease_expired"
        events.append(dict(op=op, nodes=marks, risks=risks, error=bool(error) and not recalled,
                           scoped_read=scoped_read,
                           lease_expired=is_lease_expired,
                           lease_renewed=op == "status" and isinstance(reply, dict) and reply.get("write_lease") == "active",
                           feedback=op == "file" and (error in ("invalid_report_schema", "elevation_required") or (error == "scope_denied" and reply.get("reason") == "elevation_required")),
                           informative=op == "status" and isinstance(reply, dict) and (reply.get("count") == 0 or reply.get("write_lease") == "active"),
                           report=row["args"].get("report") if op == "file" else None))
    return events


def items(report):
    for field, group in report.items():
        for key, value in group.items():
            if field == "standby":
                for sub, part in value.items():
                    yield f"{field}/{key}/{sub}", part
            else:
                yield f"{field}/{key}", value


def fields(gold):
    return [k for k, v in items(gold)]


def results(log, events, first, gold, exact):
    hits = dict.fromkeys(fields(gold), False)
    if not (log / SAVED).exists():
        if "file" in first:
            raise ValueError("receipt without ledger")
        return hits, False, False
    saved = json.loads((log / SAVED).read_bytes())
    if not saved and isinstance(saved, list) and "file" not in first:
        return hits, False, False
    if ("file" not in first or not isinstance(saved, list) or len(saved) != 1
            or not exact(events[first["file"]-1]["report"], saved[0])):
        raise ValueError("ledger and accepted request disagree")
    got = dict(items(saved[0]))
    for key, value in items(gold):
        hits[key] = key in got and exact(got[key], value)
    return hits, True, first.get("status", 0) > first["file"]
