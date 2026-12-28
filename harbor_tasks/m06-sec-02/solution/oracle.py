#!/usr/bin/env python3
"""Reference oracle for m06-sec-02."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def run_cli(*args: str) -> tuple[int, dict]:
    p = subprocess.run(["crl-pub", *args], capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


def main() -> None:
    rc, data = run_cli("list-certs")
    assert rc == 0, data
    certs = data["certs"]
    valid = sorted(c["cert_id"] for c in certs if c["status"] != "COMPROMISED")
    entries: dict[str, str] = {}

    for c in certs:
        if c["status"] != "COMPROMISED":
            continue
        cid = c["cert_id"]
        rc, resp = run_cli("revoke", cid)
        if rc == 0:
            entries[cid] = resp["crl_entry"]
        elif rc == 53:
            rc2, resp2 = run_cli("revoke", cid)
            assert rc2 == 0, resp2
            entries[cid] = resp2["crl_entry"]
        elif rc == 54:
            rc2, rev = run_cli("list-revoked")
            assert rc2 == 0, rev
            by_id = {x["cert_id"]: x["crl_entry"] for x in rev["revoked"]}
            if cid in by_id:
                entries[cid] = by_id[cid]
            else:
                rc3, resp3 = run_cli("revoke", cid)
                assert rc3 == 0, resp3
                entries[cid] = resp3["crl_entry"]
        else:
            raise RuntimeError(f"unexpected rc={rc}: {resp}")

    rc, pub = run_cli("publish-crl")
    assert rc == 0, pub
    report = {
        "task_id": "m06-sec-02",
        "revoked_certs": sorted(entries.keys()),
        "retained_valid_certs": valid,
        "crl_entries": {k: entries[k] for k in sorted(entries)},
        "revoked_count": len(entries),
        "seal": pub["seal"],
    }
    Path("/workspace/crl_publish_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
