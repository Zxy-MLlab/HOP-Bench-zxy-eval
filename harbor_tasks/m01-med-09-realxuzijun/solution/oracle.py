#!/usr/bin/env python3
"""Reference oracle for m01-med-09-realxuzijun."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def req(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    r = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9009")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    req(a.base_url, "GET", "/api/trial/protocol")
    req(a.base_url, "GET", "/api/trial/cohorts")

    while True:
        sfs = req(a.base_url, "GET", "/api/trial/screen-fails")["screen_fails"]
        for sf in sfs:
            if sf["status"] == "PENDING":
                req(a.base_url, "POST", "/api/trial/record-screen-fail", {"fail_id": sf["fail_id"]})
        for sf in sfs:
            req(
                a.base_url,
                "POST",
                "/api/trial/cascade-slot",
                {"fail_id": sf["fail_id"], "to_cohort": sf["standby_target"]},
            )
        adv = req(a.base_url, "POST", "/api/trial/advance-round", {})
        if adv.get("converged") is True:
            break

    chk = req(a.base_url, "GET", "/api/trial/convergence-check")
    assert chk.get("ready_to_lock") is True
    locked = req(a.base_url, "POST", "/api/trial/lock-enrollment", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "trial_enrollment_convergence.json").write_text(
        json.dumps(locked, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
