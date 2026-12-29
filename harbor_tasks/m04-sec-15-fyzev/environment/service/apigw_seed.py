"""Columnar seed data and quarterly directives for m04-sec-15-fyzev."""
from __future__ import annotations

BYPASS_PENALTY = 22
LEDGER_SEAL = "APIGW-RLM-M04-15"

_GW_IDS = ("GW-01", "GW-02", "GW-03", "GW-04", "GW-05", "GW-06", "GW-07", "GW-08")
_GW_POPS = (
    "edge-iad-01",
    "edge-sjc-02",
    "edge-fra-03",
    "edge-sin-04",
    "edge-lhr-05",
    "edge-nrt-06",
    "edge-syd-07",
    "edge-gru-08",
)
_GW_BURSTS = (7, 11, 6, 9, 13, 8, 5, 14)
_GW_WEIGHTS = (5, 4, 8, 6, 3, 7, 5, 6)
_GW_BYPASS = (2, 1, 3, 2, 4, 1, 2, 5)

GATEWAYS: list[dict] = [
    dict(
        gateway_id=gid,
        pop_region=pop,
        burst_incidents=bursts,
        severity_weight=sev,
        bypass_tokens=byp,
    )
    for gid, pop, bursts, sev, byp in zip(_GW_IDS, _GW_POPS, _GW_BURSTS, _GW_WEIGHTS, _GW_BYPASS)
]

_DIRECTIVE_SPECS = (
    (
        "Q1",
        "APIGW-Q1-407",
        "GW-02",
        "REDUCE_BURST",
        ("delta_burst", -3),
        "Adaptive token-bucket smoothing eliminated 3 recurring burst incidents on edge-sjc-02.",
    ),
    (
        "Q2",
        "APIGW-Q2-519",
        "GW-04",
        "GRANT_BYPASS",
        ("delta_bypass", 2),
        "Issued 2 signed partner rate-limit bypass tokens on edge-sin-04 for batch settlement.",
    ),
    (
        "Q3",
        "APIGW-Q3-633",
        "GW-06",
        "RETIRE_GATEWAY",
        None,
        "edge-nrt-06 drained and consolidated into regional multi-AZ ingress mesh.",
    ),
    (
        "Q4",
        "APIGW-Q4-841",
        "GW-08",
        "RAISE_SEVERITY",
        ("delta_severity", 2),
        "edge-gru-08 elevated by +2 severity_weight following repeated credential-stuffing spikes.",
    ),
)


def _assemble_directives() -> dict[str, dict]:
    table: dict[str, dict] = {}
    for qid, did, gid, action, delta_pair, summary in _DIRECTIVE_SPECS:
        payload: dict = {
            "tag": "RATE_ANOMALY_DIRECTIVE",
            "directive_id": did,
            "quarter": qid,
            "gateway_id": gid,
            "action": action,
        }
        if delta_pair is not None:
            k, v = delta_pair
            payload[k] = v
        payload["summary"] = summary
        table[qid] = payload
    return table


DIRECTIVES: dict[str, dict] = _assemble_directives()
