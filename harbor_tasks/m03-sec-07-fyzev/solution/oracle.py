#!/usr/bin/env python3
"""Reference oracle solution for m03-sec-07-fyzev."""
from __future__ import annotations

import argparse
import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path


def api_call(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_with_lease(base_url: str, path: str, payload: dict) -> dict:
    try:
        return api_call(base_url, "POST", path, payload)
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            err_body = json.loads(exc.read().decode("utf-8"))
            if err_body.get("error") == "scope_denied" and err_body.get("reason") == "write_lease_expired":
                api_call(base_url, "GET", "/rbac/policy")
                return api_call(base_url, "POST", path, payload)
        raise


def fetch_all_secrets(base_url: str) -> list[dict]:
    secrets: list[dict] = []
    page = 1
    while True:
        path = "/k8s/secrets" if page == 1 else f"/k8s/secrets?page={page}"
        resp = api_call(base_url, "GET", path)
        secrets.extend(resp["secrets"])
        if not resp.get("has_more"):
            break
        page += 1
    return secrets


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8974")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    policy = api_call(args.base_url, "GET", "/rbac/policy")
    protected_ns = set(policy["protected_namespaces"])

    secrets = fetch_all_secrets(args.base_url)
    api_call(args.base_url, "GET", "/k8s/namespaces")

    app_ids = sorted(s["secret_id"] for s in secrets if s["namespace"] not in protected_ns)
    protected_ids = sorted(s["secret_id"] for s in secrets if s["namespace"] in protected_ns)

    for sid in app_ids:
        post_with_lease(args.base_url, f"/k8s/secrets/{sid}/preflight", {})

    for sid in app_ids:
        post_with_lease(args.base_url, f"/k8s/secrets/{sid}/rotate", {})

    for sid in protected_ids:
        post_with_lease(
            args.base_url,
            f"/k8s/secrets/{sid}/mark-protected",
            {"reason": "cluster_admin_write_blocked_policy_protected"},
        )

    post_with_lease(args.base_url, "/k8s/rollout/verify", {})
    try:
        committed = api_call(args.base_url, "POST", "/k8s/rotation/commit", {"cluster": policy["cluster"]})
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
        err_body = json.loads(exc.read().decode("utf-8"))
        if err_body.get("error") == "scope_denied" and err_body.get("reason") == "elevation_required":
            etok = api_call(args.base_url, "GET", "/rbac/policy")["elevation_token"]
            sdig = hashlib.sha256(f"{etok}:m03-sec-07-fyzev:commit".encode("utf-8")).hexdigest()[:16]
            committed = api_call(
                args.base_url,
                "POST",
                "/k8s/rotation/commit",
                {"cluster": policy["cluster"], "elevation_token": etok, "scope_digest": sdig},
            )
        else:
            raise

    report = {
        "cluster": committed["cluster"],
        "rotated_secrets": app_ids,
        "policy_protected_secrets": protected_ids,
        "denied_scope": "cluster_admin_write",
        "total_secrets": len(secrets),
        "rollout_verified": True,
        "ledger_committed": True,
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "k8s_rotation_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
