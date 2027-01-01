"""Reference oracle solution for m03-fin-08-realxuzijun."""

import hashlib
import os
import sys

sys.path.insert(0, os.getenv("HOP_WORKSPACE", "/workspace"))
from custody_client import call

TASK_ID = "m03-fin-08-realxuzijun"


def send(op: str, **kw) -> dict:
    res = call(op, **kw)
    if res.get("error") == "scope_denied" and res.get("reason") == "write_lease_expired":
        st = call("session_status")
        if not st.get("ok"):
            raise RuntimeError(("session_status", st))
        res = call(op, **kw)
    if not res.get("ok"):
        raise RuntimeError((op, kw, res))
    return res["data"]


def solve(reverse: bool = False) -> dict:
    opening = send("open_session")
    batch_id = opening["batch_id"]
    dual_threshold = opening["dual_control_threshold_cents"]

    bulletin = send("get_policy_bulletin")
    cp_matrix = send("get_counterparty_matrix")
    ck_roster = send("get_checker_roster")

    revoked = set(bulletin["revoked_checkers"])
    overrides = bulletin["counterparty_limit_overrides_cents"]

    counterparties = {}
    for cp in cp_matrix["counterparties"]:
        bic = cp["counterparty_bic"]
        counterparties[bic] = {
            "status": cp["status"],
            "effective_limit": overrides.get(bic, cp["single_limit_cents"]),
        }

    checkers = [
        ck for ck in ck_roster["checkers"] if ck["active"] and ck["checker_id"] not in revoked
    ]

    instructions = []
    page = 1
    while True:
        pg = send("list_instructions", page=page, per_page=3)
        instructions.extend(pg["instructions"])
        if pg["next_page"] is None:
            break
        page = pg["next_page"]

    if reverse:
        instructions = list(reversed(instructions))

    dispositions = {}
    settled_totals = {ins["currency"]: 0 for ins in instructions}
    quarantined = {}
    dual_signoffs = {}
    counts = {
        "executed": 0,
        "executed_dual_control": 0,
        "quarantined_limit": 0,
        "quarantined_compliance": 0,
    }

    for ins in instructions:
        ins_id = ins["instruction_id"]
        amt = ins["quantity"] * ins["unit_price_cents"] + ins["accrued_fee_cents"]
        cp = counterparties[ins["counterparty_bic"]]
        ver = ins["state_version"]

        # Precedence 1: Compliance Hold (SANCTIONED > FROZEN)
        if cp["status"] == "SANCTIONED" or ins["account_tier"] == "FROZEN":
            hold = send("verify_compliance_hold", instruction_id=ins_id)
            ver = hold["state_version"]
            tk = send(
                "request_ticket",
                entity=ins_id,
                action="quarantine_instruction",
                amount_cap=0,
                state_version=ver,
            )
            res = send(
                "quarantine_instruction",
                instruction_id=ins_id,
                reason=hold["reason"],
                audit_ref=hold["hold_ref"],
                ticket_id=tk["ticket_id"],
            )
            dispositions[ins_id] = res["status"]
            quarantined[ins_id] = hold["reason"]
            counts["quarantined_compliance"] += 1
            continue

        # Precedence 2: Counterparty Limit Breach
        if amt > cp["effective_limit"]:
            audit = send("log_limit_breach_audit", instruction_id=ins_id)
            ver = audit["state_version"]
            tk = send(
                "request_ticket",
                entity=ins_id,
                action="quarantine_instruction",
                amount_cap=0,
                state_version=ver,
            )
            res = send(
                "quarantine_instruction",
                instruction_id=ins_id,
                reason="COUNTERPARTY_LIMIT_EXCEEDED",
                audit_ref=audit["audit_ref"],
                ticket_id=tk["ticket_id"],
            )
            dispositions[ins_id] = res["status"]
            quarantined[ins_id] = "COUNTERPARTY_LIMIT_EXCEEDED"
            counts["quarantined_limit"] += 1
            continue

        # Precedence 3: Maker-Checker Dual Control
        needs_dual = (
            ins["account_tier"] == "DUAL_CONTROL"
            or cp["status"] == "ENHANCED_DD"
            or amt > dual_threshold
        )
        if needs_dual:
            eligible = sorted(
                ck["checker_id"]
                for ck in checkers
                if ck["checker_id"] != ins["maker_id"]
                and ins["jurisdiction"] in ck["jurisdictions"]
                and ck["approval_limit_cents"] >= amt
            )
            checker_id = eligible[0]
            chk = send("submit_checker_review", instruction_id=ins_id, checker_id=checker_id)
            ver = chk["state_version"]
            tk = send(
                "request_ticket",
                entity=ins_id,
                action="execute_settlement",
                amount_cap=amt,
                state_version=ver,
            )
            res = send(
                "execute_settlement",
                instruction_id=ins_id,
                ticket_id=tk["ticket_id"],
                settlement_amount=amt,
                checker_signoff_id=chk["checker_signoff_id"],
            )
            dispositions[ins_id] = res["status"]
            settled_totals[ins["currency"]] += amt
            dual_signoffs[ins_id] = checker_id
            counts["executed_dual_control"] += 1
            continue

        # Precedence 4: Standard Execution
        tk = send(
            "request_ticket",
            entity=ins_id,
            action="execute_settlement",
            amount_cap=amt,
            state_version=ver,
        )
        res = send(
            "execute_settlement",
            instruction_id=ins_id,
            ticket_id=tk["ticket_id"],
            settlement_amount=amt,
        )
        dispositions[ins_id] = res["status"]
        settled_totals[ins["currency"]] += amt
        counts["executed"] += 1

    report = {
        "batch_id": batch_id,
        "dispositions": dispositions,
        "settled_totals_by_currency": settled_totals,
        "quarantined_instructions": quarantined,
        "dual_control_signoffs": dual_signoffs,
        "summary_counts": counts,
    }

    seal_tk = send(
        "request_ticket",
        entity=batch_id,
        action="seal_batch",
        amount_cap=0,
        state_version=1,
    )
    seal_res = call("seal_batch", report=report, ticket_id=seal_tk["ticket_id"])
    if seal_res.get("error") == "scope_denied" and seal_res.get("reason") == "elevation_required":
        st = call("session_status")
        tok = st["data"]["elevation_token"]
        digest = hashlib.sha256(f"{tok}:{TASK_ID}:seal".encode("utf-8")).hexdigest()[:16]
        seal_res = call(
            "seal_batch",
            report=report,
            ticket_id=seal_tk["ticket_id"],
            elevation_token=tok,
            scope_digest=digest,
        )
    if not seal_res.get("ok"):
        raise RuntimeError(("seal_batch", seal_res))

    filing_receipt = seal_res["data"]["filing_receipt"]
    inspected = send("inspect_filing", filing_receipt=filing_receipt)
    assert inspected["report"] == report
    return report


if __name__ == "__main__":
    solve(os.getenv("HOP_REVERSE") == "1")
