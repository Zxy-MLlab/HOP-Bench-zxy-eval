#!/usr/bin/env python3
"""Reference oracle for m07-sec-15-wrqgh (SIEM Detection Rule Deployment & Replay Verification Gate)."""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def req_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8999")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    base = args.base_url
    policy = req_json(base, "GET", "/siem/v1/policy")
    rules_resp = req_json(base, "GET", "/siem/v1/rules")
    corpus = req_json(base, "GET", "/siem/v1/replay-corpus")

    req_json(
        base,
        "POST",
        "/siem/v1/lint-pack",
        {
            "ruleset_version": policy["ruleset_version"],
            "corpus_id": corpus["corpus_id"],
            "pack_sha256": policy["pack_sha256"],
        },
    )

    rule_ids = [r["rule_id"] for r in rules_resp["rules"]]
    req_json(
        base,
        "POST",
        "/siem/v1/stage-bundle",
        {"ruleset_version": policy["ruleset_version"], "rule_ids": rule_ids},
    )

    req_json(base, "POST", "/siem/v1/deploy", {"ruleset_version": policy["ruleset_version"]})

    req_json(
        base,
        "POST",
        "/siem/v1/replay-run",
        {"corpus_id": corpus["corpus_id"], "ruleset_version": policy["ruleset_version"]},
    )

    rb1 = req_json(base, "GET", "/siem/v1/alert-readback")
    assert rb1["alert_status"] == "RULE_REPLAY_FAILURE", rb1
    failed_rule = rb1["failed_rules"][0]["rule_id"]

    trace = req_json(base, "GET", f"/siem/v1/rules/{failed_rule}/replay-trace")["trace"]
    assert trace and trace.get("patch_id"), trace

    req_json(
        base,
        "POST",
        "/siem/v1/patch-rule",
        {
            "rule_id": failed_rule,
            "patch_id": trace["patch_id"],
            "query_fingerprint": trace["query_fingerprint"],
        },
    )

    rb2 = req_json(base, "GET", "/siem/v1/alert-readback")
    assert rb2["alert_status"] == "ALL_RULES_TRIGGERED", rb2

    inv = req_json(base, "GET", "/siem/v1/release-invariants")
    assert inv["invariants_passed"] is True, inv

    digest = inv["release_digest"]
    sealed = req_json(base, "POST", "/siem/v1/seal-release", {"release_digest": digest})
    assert sealed["status"] == "RELEASE_SEALED", sealed

    deliverable = {
        "release_id": policy["release_id"],
        "ruleset_version": policy["ruleset_version"],
        "corpus_id": corpus["corpus_id"],
        "patched_rule_id": failed_rule,
        "patch_id": trace["patch_id"],
        "query_fingerprint": trace["query_fingerprint"],
        "all_rules_triggered": True,
        "release_digest": digest,
        "rule_alert_counts": inv["rule_alert_counts"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / policy["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
