#!/usr/bin/env python3
"""Reference oracle for m01-med-05-kindness-7."""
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
    ap.add_argument("--base-url", default="http://127.0.0.1:9007")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    req(a.base_url, "GET", "/api/surge/status")
    req(a.base_url, "GET", "/api/surge/hospitals")

    while True:
        evs = req(a.base_url, "GET", "/api/surge/events")["events"]
        for ev in evs:
            if ev["status"] == "OPEN":
                req(a.base_url, "POST", "/api/surge/ack-event", {"event_id": ev["event_id"]})
        for ev in evs:
            req(
                a.base_url,
                "POST",
                "/api/surge/transfer",
                {
                    "event_id": ev["event_id"],
                    "from_hospital": ev["source_hospital"],
                    "to_hospital": ev["recommended_receiver"],
                    "patients": ev["deficit_patients"],
                },
            )
        adv = req(a.base_url, "POST", "/api/surge/advance", {})
        if adv.get("converged") is True:
            break

    rd = req(a.base_url, "GET", "/api/surge/readiness")
    assert rd.get("ready_to_finalize") is True
    fin = req(a.base_url, "POST", "/api/surge/finalize", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "icu_surge_triage_report.json").write_text(
        json.dumps(fin, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
