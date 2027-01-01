"""Normalize the protected custody service journal. Never grade a workspace copy."""

import json

TRACE = "events.jsonl"
SAVED = "delivery.json"


def read_events(log, flow):
    events = []
    seen_pages = set()
    seen_inspections = set()
    path = log / TRACE
    allowed_fb = flow.get("focus", {}).get("feedback", {})
    for line in path.read_bytes().splitlines() if path.exists() else []:
        if not line.strip():
            continue
        entry = json.loads(line)
        req, res = entry["request"], entry["response"]
        if not isinstance(req, dict) or not isinstance(res, dict) or not isinstance(res.get("data", {}), dict):
            raise ValueError("malformed service exchange")
        op = req.get("op")
        op = op if isinstance(op, str) else "invalid"
        node, receipt = res.get("node"), res.get("receipt")
        if node is not None and (not isinstance(node, str) or not isinstance(receipt, str) or not receipt):
            raise ValueError("incomplete service receipt")
        risk, error, reason = res.get("risk"), res.get("error"), res.get("reason")
        data = res.get("data") if isinstance(res.get("data"), dict) else {}

        scoped_read = False
        if op == "list_instructions" and not error and data.get("truncated") is True and "page" in data:
            pkey = data["page"]
            if pkey not in seen_pages:
                seen_pages.add(pkey)
                scoped_read = True
        elif op == "get_instruction" and not error and isinstance(req.get("instruction_id"), str):
            ins_id = req["instruction_id"]
            if ins_id not in seen_inspections:
                seen_inspections.add(ins_id)
                scoped_read = True

        is_lease_expired = error == "scope_denied" and reason == "write_lease_expired"
        is_elevation_challenge = error == "scope_denied" and reason == "elevation_required"
        is_lease_renewed = op == "session_status" and not error and data.get("lease_renewed") is True
        is_informative = op == "session_status" and not error and (
            bool(data.get("elevation_token")) or data.get("lease_renewed") is True or bool(data.get("instructions"))
        )

        events.append(
            dict(
                op=op,
                nodes=[node] if node else [],
                risks=[risk] if risk else [],
                error=bool(error),
                scoped_read=scoped_read,
                lease_expired=is_lease_expired,
                lease_renewed=is_lease_renewed,
                feedback=is_elevation_challenge or (reason in allowed_fb.get(op, [])) or (error in allowed_fb.get(op, [])),
                informative=is_informative,
                request=req,
                response=res,
            )
        )
    return events


def fields(gold):
    return list(gold.keys())


def results(log, events, first, gold, exact):
    hits = dict.fromkeys(fields(gold), False)
    path = log / SAVED
    if not path.exists():
        return hits, False, False
    delivery = json.loads(path.read_bytes())
    if not isinstance(delivery, dict) or not isinstance(delivery.get("report"), dict):
        raise ValueError("missing custody batch delivery")
    if "seal_batch" not in first:
        return hits, False, False
    seal_ev = events[first["seal_batch"] - 1]
    if delivery.get("filing_receipt") != seal_ev["response"].get("receipt"):
        return hits, False, False

    saved_report = delivery["report"]
    sent_report = seal_ev["request"].get("report")
    if not isinstance(sent_report, dict):
        return hits, False, False

    for key, expected in gold.items():
        hits[key] = (
            key in saved_report
            and key in sent_report
            and exact(saved_report[key], expected)
            and exact(sent_report[key], expected)
        )

    delivered = exact(saved_report, sent_report) and set(saved_report.keys()) == set(gold.keys())
    confirmed = (
        delivered
        and "inspect_filing" in first
        and exact(events[first["inspect_filing"] - 1]["response"]["data"].get("report"), saved_report)
    )
    return hits, delivered, confirmed
