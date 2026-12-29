"""Seed data and quarterly rate-anomaly directives for m04-sec-15-fyzev."""
from __future__ import annotations

BYPASS_PENALTY = 22

GATEWAYS = [
    {"gateway_id": "GW-01", "pop_region": "edge-iad-01", "burst_incidents": 7, "severity_weight": 5, "bypass_tokens": 2},
    {"gateway_id": "GW-02", "pop_region": "edge-sjc-02", "burst_incidents": 11, "severity_weight": 4, "bypass_tokens": 1},
    {"gateway_id": "GW-03", "pop_region": "edge-fra-03", "burst_incidents": 6, "severity_weight": 8, "bypass_tokens": 3},
    {"gateway_id": "GW-04", "pop_region": "edge-sin-04", "burst_incidents": 9, "severity_weight": 6, "bypass_tokens": 2},
    {"gateway_id": "GW-05", "pop_region": "edge-lhr-05", "burst_incidents": 13, "severity_weight": 3, "bypass_tokens": 4},
    {"gateway_id": "GW-06", "pop_region": "edge-nrt-06", "burst_incidents": 8, "severity_weight": 7, "bypass_tokens": 1},
    {"gateway_id": "GW-07", "pop_region": "edge-syd-07", "burst_incidents": 5, "severity_weight": 5, "bypass_tokens": 2},
    {"gateway_id": "GW-08", "pop_region": "edge-gru-08", "burst_incidents": 14, "severity_weight": 6, "bypass_tokens": 5},
]

DIRECTIVES = {
    "Q1": {
        "tag": "RATE_ANOMALY_DIRECTIVE",
        "directive_id": "APIGW-Q1-407",
        "quarter": "Q1",
        "gateway_id": "GW-02",
        "action": "REDUCE_BURST",
        "delta_burst": -3,
        "summary": "Adaptive token-bucket smoothing eliminated 3 recurring burst incidents on edge-sjc-02.",
    },
    "Q2": {
        "tag": "RATE_ANOMALY_DIRECTIVE",
        "directive_id": "APIGW-Q2-519",
        "quarter": "Q2",
        "gateway_id": "GW-04",
        "action": "GRANT_BYPASS",
        "delta_bypass": 2,
        "summary": "Issued 2 signed partner rate-limit bypass tokens on edge-sin-04 for batch settlement.",
    },
    "Q3": {
        "tag": "RATE_ANOMALY_DIRECTIVE",
        "directive_id": "APIGW-Q3-633",
        "quarter": "Q3",
        "gateway_id": "GW-06",
        "action": "RETIRE_GATEWAY",
        "summary": "edge-nrt-06 drained and consolidated into regional multi-AZ ingress mesh.",
    },
    "Q4": {
        "tag": "RATE_ANOMALY_DIRECTIVE",
        "directive_id": "APIGW-Q4-841",
        "quarter": "Q4",
        "gateway_id": "GW-08",
        "action": "RAISE_SEVERITY",
        "delta_severity": 2,
        "summary": "edge-gru-08 elevated by +2 severity_weight following repeated credential-stuffing spikes.",
    },
}

LEDGER_SEAL = "APIGW-RLM-M04-15"
