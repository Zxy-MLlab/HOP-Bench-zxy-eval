#!/usr/bin/env python3
"""Reference oracle for m07-sec-01-felix-robot."""
from __future__ import annotations

import argparse
import hashlib
import json
import urllib.request
from pathlib import Path


def call(base: str, method: str, path: str, body=None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8995")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    controls = call(base, "GET", "/api/soc2/controls")["controls"]
    artifacts = {a["control_id"]: a for a in call(base, "GET", "/api/soc2/artifacts/manifest")["artifacts"]}
    policy = call(base, "GET", "/api/soc2/policy")
    waivers = {w["control_id"]: w["reason_code"] for w in call(base, "GET", "/api/soc2/exemptions")["waivers"]}

    in_scope = set(policy["in_scope_tiers"])
    min_ret = int(policy["min_retention_days"])
    reject_pii = bool(policy["reject_unredacted_pii"])

    eligible = []
    excluded = {}
    for c in sorted(controls, key=lambda x: x["control_id"]):
        cid = c["control_id"]
        art = artifacts[cid]
        if cid in waivers:
            excluded[cid] = waivers[cid]
        elif c["scope_tier"] not in in_scope or int(c["retention_days"]) < min_ret:
            excluded[cid] = "OUT_OF_AUDIT_SCOPE"
        elif reject_pii and art["contains_pii_unredacted"]:
            excluded[cid] = "UNREDACTED_PII_BLOCKED"
        elif int(art["file_bytes"]) < int(c["required_min_bytes"]):
            excluded[cid] = "TRUNCATED_ARTIFACT"
        else:
            eligible.append((cid, art["computed_sha256"]))

    prev = policy["hash_chain_genesis"]
    chain_links = []
    for cid, sha in eligible:
        link_hash = hashlib.sha256(f"{prev}:{cid}:{sha}".encode("utf-8")).hexdigest()
        chain_links.append({"control_id": cid, "computed_sha256": sha, "link_hash": link_hash})
        prev = link_hash
    chain_root = prev

    call(
        base,
        "POST",
        "/api/soc2/chain/preview",
        {"chain_links": chain_links, "chain_root": chain_root, "excluded_controls": excluded},
    )
    call(
        base,
        "POST",
        "/api/soc2/stage",
        {"artifacts": chain_links, "excluded_controls": excluded},
    )
    call(base, "GET", "/api/soc2/vault/status")
    rb1 = call(base, "GET", "/api/soc2/vault/readback")

    reuploaded = []
    for entry in rb1["entries"]:
        if entry["status"] != "MATCHED":
            call(
                base,
                "POST",
                "/api/soc2/stage/reupload",
                {
                    "control_id": entry["control_id"],
                    "computed_sha256": entry["expected_sha256"],
                    "reupload_reason": "VAULT_DIGEST_CORRUPTION",
                },
            )
            reuploaded.append(entry["control_id"])

    rb2 = call(base, "GET", "/api/soc2/vault/readback")
    assert rb2["all_digests_valid"] is True and rb2["mismatch_count"] == 0

    seal = call(base, "POST", "/api/soc2/attest/seal", {})
    deliverable = {
        "task_id": "m07-sec-01-felix-robot",
        "staged_controls": sorted(x["control_id"] for x in chain_links),
        "excluded_controls": {k: excluded[k] for k in sorted(excluded)},
        "reuploaded_controls": sorted(reuploaded),
        "verified_chain_root": seal["verified_chain_root"],
        "readback_verified": seal["readback_verified"],
        "attestation_seal": seal["attestation_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "soc2_attestation_package.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
