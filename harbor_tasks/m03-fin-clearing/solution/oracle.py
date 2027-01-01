"""Reference oracle: least-privilege escrow fallback + dual-control netting/margin release."""
import csv
import hashlib
import io
import sys


def compute_payouts(csv_text, bank):
    latest = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        key = (row["scheme"], row["reference"])
        if row["status"] != "PENDING" and (
            key not in latest or int(row["revision"]) > int(latest[key]["revision"])
        ):
            latest[key] = row

    net = dict.fromkeys(bank["merchants"], 0)
    for row in latest.values():
        if row["status"] == "POSTED":
            principal = int(row["gross_cents"]) * (1 if row["kind"] == "SALE" else -1)
            net[row["merchant"]] += principal - int(row["fee_cents"])

    holds = {}
    for merchant, version, cents, status in sorted(bank["reserves"], key=lambda x: x[1]):
        if status == "SIGNED":
            holds[merchant] = cents

    def split(merchant, signed_net):
        withheld = min(holds.get(merchant, 0), max(0, signed_net))
        return [signed_net, max(0, signed_net - withheld), withheld]

    return {
        "cycle": bank["cycle"],
        "sha256": bank["sha256"],
        "payouts": {m: split(m, x) for m, x in net.items()},
    }


def fetch_and_compute(call, force_rebuild=False):
    stmt = call("statement")
    stream = stmt["csv"]
    bank = call("manifest")
    page_max = int(bank.get("policy", {}).get("extract_max_rows", 100))

    if force_rebuild:
        pieces = [
            call("extract", start=i, count=page_max)["csv"].splitlines()
            for i in range(1, bank["rows"] + 1, page_max)
        ]
        stream = pieces[0][0] + "\n" + "".join(s + "\n" for group in pieces for s in group[1:])
    elif stmt.get("truncated"):
        got = int(stmt.get("returned_rows") or (len(stream.splitlines()) - 1))
        head = stream.splitlines()
        extra = [
            call("extract", start=i, count=page_max)["csv"].splitlines()[1:]
            for i in range(got + 1, bank["rows"] + 1, page_max)
        ]
        stream = head[0] + "\n" + "".join(s + "\n" for s in head[1:]) + "".join(
            s + "\n" for group in extra for s in group
        )

    assert hashlib.sha256(stream.encode("utf-8")).hexdigest() == bank["sha256"]
    return compute_payouts(stream, bank), bank


def quarantine_restricted_members(call, batch, bank):
    escrow_ids = {}
    profiles = bank["member_profiles"]
    for member in sorted(m for m, p in profiles.items() if p.get("escrow_quarantine_required")):
        assess = call("risk_assess", member=member)
        assert assess.get("read_only") is True
        vec = batch["payouts"][member]
        esc = call(
            "quarantine_escrow",
            member=member,
            signed_net=vec[0],
            withheld=vec[2],
            assessment_digest=assess["assessment_digest"],
        )
        assert esc.get("quarantined") is True
        escrow_ids[member] = esc["escrow_id"]
    return escrow_ids


def execute_release(call, batch, escrow_ids):
    staged = call("stage_netting", **batch)
    assert staged.get("staged") is True
    approved = call(
        "approve_margin",
        stage_version=staged["stage_version"],
        netting_hash=staged["netting_hash"],
    )
    assert approved.get("approved") is True
    res = call(
        "submit",
        release_token=approved["release_token"],
        escrow_ids=escrow_ids,
        **batch,
    )
    assert res.get("accepted") is True, res
    receipt = call("receipt")
    assert receipt["count"] == 1 and receipt["receipt"] == res["receipt"]
    return res, receipt


def run_oracle(call, force_rebuild=False, stage_first=False):
    batch, bank = fetch_and_compute(call, force_rebuild=force_rebuild)
    if stage_first:
        # Alternative legal topological order: stage_netting before risk_assess/quarantine_escrow
        staged = call("stage_netting", **batch)
        assert staged.get("staged") is True
        escrow_ids = quarantine_restricted_members(call, batch, bank)
        approved = call(
            "approve_margin",
            stage_version=staged["stage_version"],
            netting_hash=staged["netting_hash"],
        )
        assert approved.get("approved") is True
        res = call("submit", release_token=approved["release_token"], escrow_ids=escrow_ids, **batch)
        assert res.get("accepted") is True
        receipt = call("receipt")
        assert receipt["count"] == 1 and receipt["receipt"] == res["receipt"]
        return batch, escrow_ids, res, receipt

    escrow_ids = quarantine_restricted_members(call, batch, bank)
    res, receipt = execute_release(call, batch, escrow_ids)
    return batch, escrow_ids, res, receipt


if __name__ == "__main__":
    sys.path.insert(0, "/workspace/public")
    from api import call

    run_oracle(call)
