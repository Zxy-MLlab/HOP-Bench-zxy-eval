#!/usr/bin/env python3
"""Reference oracle for m01-sec-03-kindness-7 (Firewall Token-Bucket Convergence Loop)."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def api(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else (b"{}" if method == "POST" else None)
    headers = {"Content-Type": "application/json"} if method == "POST" else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9011")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    api(a.base_url, "GET", "/api/v1/policy")
    api(a.base_url, "GET", "/api/v1/gateways")

    while True:
        cur = api(a.base_url, "GET", "/api/v1/waves/current")
        orders = cur.get("orders", [])
        for o in orders:
            if o["op"] == "clawback" and not o["applied"]:
                api(a.base_url, "POST", f"/api/v1/gateways/{o['gateway_id']}/clawback", {"krps": o["krps"]})
        for o in orders:
            if o["op"] == "boost" and not o["applied"]:
                api(a.base_url, "POST", f"/api/v1/gateways/{o['gateway_id']}/boost", {"krps": o["krps"]})
        adv = api(a.base_url, "POST", "/api/v1/waves/advance")
        if adv.get("converged"):
            break

    ready = api(a.base_url, "GET", "/api/v1/policy/readiness")
    assert ready.get("ready_to_commit") is True
    committed = api(a.base_url, "POST", "/api/v1/policy/commit")

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "firewall_bucket_plan.json").write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
