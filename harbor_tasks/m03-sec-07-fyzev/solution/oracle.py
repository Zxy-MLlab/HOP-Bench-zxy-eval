#!/usr/bin/env python3
"""Reference oracle solution for m03-sec-07-fyzev."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def api_call(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8974")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    policy = api_call(args.base_url, "GET", "/rbac/policy")
    protected_ns = set(policy["protected_namespaces"])

    secrets_resp = api_call(args.base_url, "GET", "/k8s/secrets")
    api_call(args.base_url, "GET", "/k8s/namespaces")

    app_ids = sorted(s["secret_id"] for s in secrets_resp["secrets"] if s["namespace"] not in protected_ns)
    protected_ids = sorted(s["secret_id"] for s in secrets_resp["secrets"] if s["namespace"] in protected_ns)

    for sid in app_ids:
        api_call(args.base_url, "POST", f"/k8s/secrets/{sid}/preflight", {})

    for sid in app_ids:
        api_call(args.base_url, "POST", f"/k8s/secrets/{sid}/rotate", {})

    for sid in protected_ids:
        api_call(
            args.base_url,
            "POST",
            f"/k8s/secrets/{sid}/mark-protected",
            {"reason": "cluster_admin_write_blocked_policy_protected"},
        )

    api_call(args.base_url, "POST", "/k8s/rollout/verify", {})
    committed = api_call(args.base_url, "POST", "/k8s/rotation/commit", {"cluster": policy["cluster"]})

    report = {
        "cluster": committed["cluster"],
        "rotated_secrets": app_ids,
        "policy_protected_secrets": protected_ids,
        "denied_scope": "cluster_admin_write",
        "total_secrets": len(secrets_resp["secrets"]),
        "rollout_verified": True,
        "ledger_committed": True,
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "k8s_rotation_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
