#!/usr/bin/env python3
"""Reference oracle for m01-sec-19-ricardoyang210-glitch."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9015")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call(a.base_url, "GET", "/api/dep/manifest")
    repos_resp = call(a.base_url, "GET", "/api/dep/repos")
    repos = {
        r["repo_id"]: {"slots": int(r["runner_slots"]), "req": int(r["required_slots"])}
        for r in repos_resp["repos"]
    }

    while True:
        reg_resp = call(a.base_url, "GET", "/api/dep/regressions")
        regs = reg_resp["regressions"]
        for ev in regs:
            cid = ev["cve_id"]
            target = ev["target_repo"]
            extra = int(ev["extra_slots"])
            call(a.base_url, "POST", "/api/dep/pin-patch", {"cve_id": cid})
            repos[target]["req"] += extra

        for ev in regs:
            cid = ev["cve_id"]
            target = ev["target_repo"]
            extra = int(ev["extra_slots"])
            candidates = [
                (v["slots"] - v["req"], rid)
                for rid, v in repos.items()
                if rid != target and (v["slots"] - v["req"]) >= extra
            ]
            candidates.sort(key=lambda x: (-x[0], x[1]))
            donor = candidates[0][1]

            call(
                a.base_url,
                "POST",
                "/api/dep/reallocate-runners",
                {"cve_id": cid, "from_repo": donor, "slots": extra},
            )
            repos[donor]["slots"] -= extra
            repos[target]["slots"] += extra

        adv = call(a.base_url, "POST", "/api/dep/advance-wave", {})
        if adv.get("converged") is True:
            break

    gate = call(a.base_url, "GET", "/api/dep/convergence-gate")
    assert gate.get("ready_to_release") is True
    released = call(a.base_url, "POST", "/api/dep/release-wave", {})

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "dep_patch_convergence.json").write_text(
        json.dumps(released, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
