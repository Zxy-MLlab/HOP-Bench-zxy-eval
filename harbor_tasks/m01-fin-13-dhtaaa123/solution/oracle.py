#!/usr/bin/env python3
"""Reference oracle for m01-fin-13-dhtaaa123."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def call_json(base_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url.rstrip('/')}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9005")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call_json(a.base_url, "GET", "/api/v1/program")
    call_json(a.base_url, "GET", "/api/v1/treaties")

    while True:
        adj = call_json(a.base_url, "GET", "/api/v1/adjustments")
        for cb in adj["clawbacks"]:
            if cb["status"] == "PENDING":
                call_json(a.base_url, "POST", f"/api/v1/treaties/{cb['treaty_id']}/clawback", {})
        for tu in adj["topup_plan"]:
            call_json(a.base_url, "POST", f"/api/v1/treaties/{tu['treaty_id']}/topup", {"amount_usd": tu["amount_usd"]})
        adv = call_json(a.base_url, "POST", "/api/v1/waves/advance", {})
        if adv.get("converged") is True:
            break

    chk = call_json(a.base_url, "GET", "/api/v1/convergence/check")
    assert chk.get("ready_to_close") is True, chk
    closing = call_json(a.base_url, "POST", "/api/v1/settlement/close", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "cat_reins_settlement.json").write_text(json.dumps(closing, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
