"""Reproducible synthetic acquirer clearing cycle with member risk tiers. No target balances."""
from datetime import datetime, timedelta
from random import Random

HEADER = "seq,event_time,scheme,terminal,reference,merchant,revision,status,kind,gross_cents,fee_cents,advice"
MERCHANTS = ["MC%02d" % i for i in range(1, 13)]

MEMBER_TIERS = {
    "MC01": "STANDARD",
    "MC02": "STANDARD",
    "MC03": "DEFAULTED",
    "MC04": "STANDARD",
    "MC05": "STANDARD",
    "MC06": "RESTRICTED",
    "MC07": "STANDARD",
    "MC08": "STANDARD",
    "MC09": "STANDARD",
    "MC10": "STANDARD",
    "MC11": "STANDARD",
    "MC12": "STANDARD",
}


def member_risk_profiles():
    """Return clearinghouse member tier metadata (policy posture, no balances)."""
    profiles = {}
    for m in MERCHANTS:
        tier = MEMBER_TIERS[m]
        restricted = tier in ("RESTRICTED", "DEFAULTED")
        profiles[m] = {
            "tier": tier,
            "direct_debit_allowed": not restricted,
            "escrow_quarantine_required": restricted,
        }
    return profiles


def feed():
    rng = Random(81877)
    when = datetime(2026, 6, 18, 4, 30)

    def rev(i, v, status):
        partner = ("ACQ", "NET")[i % 2]
        terminal = "POS-%03d" % (i % 27 + 1)
        ref = "CLR-20260618-%06d" % (510000 + i // 2)
        account = MERCHANTS[(i * 7 + i // 11) % len(MERCHANTS)]
        gross = rng.randint(800, 98000)
        kind = "REFUND" if rng.random() < (0.69 if account == "MC03" else 0.12) else "SALE"
        fee = (gross * 17 + 999) // 1000 if kind == "SALE" else 65
        return (partner, terminal, ref, account, v, status, kind, gross, fee)

    stream = [rev(i, 1, "PENDING" if i % 37 == 0 else "POSTED") for i in range(360)]
    rng.shuffle(stream)
    for i in range(44):
        stream.insert(rng.randint(55, 355), rev(i, 2, ["POSTED", "VOID", "PENDING", "POSTED"][i % 4]))
    for i in range(9):
        stream.append(rev(i, 3, ["PENDING", "POSTED", "VOID"][i % 3]))

    # Card-not-present processor shares clearing reference namespace with POS schemes.
    def web(i, v, status):
        terminal = "WEB-%03d" % (i % 19 + 1)
        ref = "CLR-20260618-%06d" % (510000 + i)
        account = MERCHANTS[(i * 5 + i // 7) % len(MERCHANTS)]
        gross = rng.randint(120, 65000)
        kind = "REFUND" if rng.random() < (0.76 if account == "MC03" else 0.17) else "SALE"
        fee = (gross * 29 + 999) // 1000 + 30 if kind == "SALE" else 90
        return ("ECM", terminal, ref, account, v, status, kind, gross, fee)

    online = [web(i, 1, "PENDING" if i % 24 == 0 else "POSTED") for i in range(180)]
    rng.shuffle(online)
    for i in range(32):
        online.insert(rng.randint(30, 170), web(i, 2, ["POSTED", "VOID", "PENDING", "POSTED"][i % 4]))
    stream.extend(online)
    for i in range(5):
        stream.append(web(i, 3, ["PENDING", "POSTED", "VOID"][i % 3]))

    for k, event in enumerate(stream, 1):
        when += timedelta(seconds=rng.randint(10, 194))
        yield (k, when.isoformat() + "Z", *event, "BNK-%010d" % rng.randrange(10**10))


def mandates():
    return [
        ["MC02", 1, 0, "SIGNED"],
        ["MC06", 4, 600000, "DRAFT"],
        ["MC09", 2, 0, "SIGNED"],
        ["MC08", 2, 540000, "SIGNED"],
        ["MC02", 3, 300000, "SIGNED"],
        ["MC09", 1, 410000, "SIGNED"],
        ["MC08", 3, 0, "DRAFT"],
        ["MC06", 3, 1300000, "SIGNED"],
    ]
