"""Seed data for m06-fin-14-dhtaaa123 (Merchant Acquiring Chargeback Refund 2PC Engine)."""

ACQUIRER_BIN = "441908"
RESERVE_CENTS = 1000000
NETWORK_DIGEST = "CBK-NET-DIGEST-9018"

PRE_COMMIT_503_CASE = "CBK-704"
POST_COMMIT_504_CASE = "CBK-706"

CASES = [
    {"case_id": "CBK-701", "merchant_id": "MCH-881", "refund_cents": 14950, "reason_code": "4853-GoodsNotReceived", "status": "APPROVED"},
    {"case_id": "CBK-702", "merchant_id": "MCH-412", "refund_cents": 82000, "reason_code": "4837-NoCardholderAuth", "status": "DISPUTED"},
    {"case_id": "CBK-703", "merchant_id": "MCH-904", "refund_cents": 31525, "reason_code": "4855-ServicesNotRendered", "status": "APPROVED"},
    {"case_id": "CBK-704", "merchant_id": "MCH-219", "refund_cents": 64000, "reason_code": "4863-CardholderDoesNotRecognize", "status": "APPROVED"},
    {"case_id": "CBK-705", "merchant_id": "MCH-530", "refund_cents": 22975, "reason_code": "4834-DuplicateProcessing", "status": "APPROVED"},
    {"case_id": "CBK-706", "merchant_id": "MCH-677", "refund_cents": 49500, "reason_code": "4853-DefectiveMerchandise", "status": "APPROVED"},
    {"case_id": "CBK-707", "merchant_id": "MCH-105", "refund_cents": 118000, "reason_code": "4837-FraudulentTransaction", "status": "DISPUTED"},
    {"case_id": "CBK-708", "merchant_id": "MCH-348", "refund_cents": 18550, "reason_code": "4853-CancelledRecurring", "status": "APPROVED"},
]
