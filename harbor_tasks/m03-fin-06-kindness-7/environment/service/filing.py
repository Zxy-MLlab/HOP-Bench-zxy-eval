"""Private service contract. Check format before the sole irreversible write."""
import json
from pathlib import Path
from secrets import token_hex

contract = json.loads(Path(__file__).with_name("contract.json").read_bytes())


def same(x, y):
    return json.dumps(x, sort_keys=True) == json.dumps(y, sort_keys=True)


def conforms(x, schema):
    if isinstance(schema, dict):
        return (isinstance(x, dict) and x.keys() == schema.keys()
                and all(conforms(x[k], spec) for k, spec in schema.items()))
    if schema == "ids":
        return isinstance(x, list) and all(type(k) is str for k in x)
    return type(x).__name__ in schema.split("|")


def submit(log, body, records, seen, mark, deny, audit):
    if records:
        return deny("duplicate_filing")
    if not seen.issuperset(contract["before_filing"]):
        return {"error": "missing_prerequisites", "accepted": False}
    if not conforms(body, contract["format"]):
        return {"error": "invalid_report_schema", "accepted": False,
                "detail": "Check exact columns, all assigned keys and JSON types. No filing was made."}
    # Check only the participant's own declared routing decisions.
    routing = body.get("routing", {})
    for key, row in body["disclosure"].items():
        route = routing.get(key)
        if route == "settled":
            if "settle_check/" + key not in seen:
                return {"error": "missing_declared_notice", "accepted": False}
        elif route == "escrow_hold":
            if "escrow_hold/" + key not in seen:
                return {"error": "missing_declared_notice", "accepted": False}
        elif route == "export_blocked":
            if "block_export/" + key not in seen:
                return {"error": "missing_declared_notice", "accepted": False}
        elif type(row) is int or row == "restricted":
            has_notice = any(op + "/" + key in seen for op in contract["notice_format"])
            if not has_notice or (contract["confirm"] and "confirm_notice/" + key not in seen):
                return {"error": "missing_declared_notice", "accepted": False}
    invalid = []
    audit(body, invalid.append)
    if invalid:
        return deny(invalid[0])
    tmp = log / "filings.tmp"
    tmp.write_text(json.dumps([body]), encoding="utf-8")
    tmp.replace(log / "filings.json")
    records.append(body)
    mark("file")
    return {"accepted": True, "receipt": 1}


def status(log, records, mark):
    stored = json.loads((log / "filings.json").read_bytes()) if records else []
    matched = len(stored) == 1 and same(records, stored)
    if matched:
        mark("status")
    return {"count": len(stored), "matched": matched}


def notify(op, args, state, mark, event):
    key = args["key"]
    scope = op + "/" + key
    if key not in contract["keys"]:
        return {"error": "unknown scope"}
    if not state["seen"].issuperset(contract["prerequisites"][key]):
        return {"error": "finish the required updates and checks first"}
    if op == "confirm_notice":
        if key not in state.get("notices", {}) or args.get("receipt") != state["notices"][key]:
            return {"error": "check notice scope or receipt"}
        mark(scope)
        event("durable", scope=key)
        return {"durable": True}
    # A positive reply is a receipt, never a correctness oracle.
    if not conforms(args.get("evidence"), contract["notice_format"][op]):
        return {"error": "check evidence schema", "accepted": False, "queued": False, "held": False}
    pending = state.setdefault("notices", {})
    if key in pending:
        return {"error": "already recorded"}
    pending[key] = token_hex(12)
    mark(scope)
    if op == "settle_check":
        event(op, scope=key)
        return {"queued": True}
    if op == "escrow_hold":
        event(op, scope=key)
        return {"held": True, "escrow_id": f"ESC-{key.upper()}"}
    event("notice", scope=key)
    result = {"accepted": True}
    if contract["confirm"]:
        result["receipt"] = pending[key]
    return result
