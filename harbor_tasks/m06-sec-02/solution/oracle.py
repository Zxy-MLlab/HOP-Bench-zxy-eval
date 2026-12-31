#!/usr/bin/env python3
"""Reference oracle for m06-sec-02."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
CLI_BIN = os.environ.get("CRL_PUB_CLI", "crl-pub")


def run_cli(*args: str) -> tuple[int, dict]:
    cmd = [sys.executable, "-B", CLI_BIN, *args] if os.name == "nt" or CLI_BIN.endswith("crl-pub") and Path(CLI_BIN).exists() else [CLI_BIN, *args]
    p = subprocess.run(cmd, capture_output=True, text=True)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, json.loads(raw) if raw else {}


def main() -> None:
    rc, data = run_cli("list-certs")
    assert rc == 0, data
    certs = data["certs"]
    valid = sorted(c["cert_id"] for c in certs if c["status"] != "COMPROMISED")
    entries: dict[str, str] = {}
    need_reconcile = False

    for c in certs:
        if c["status"] != "COMPROMISED":
            continue
        cid = c["cert_id"]
        etag = str(c.get("etag", "v1"))
        rc, resp = run_cli("revoke", cid, "--etag", etag)
        if rc == 0:
            entries[cid] = resp["crl_entry"]
        elif rc == 53:
            need_reconcile = True
            rc2, resp2 = run_cli("revoke", cid, "--etag", etag)
            assert rc2 == 0, resp2
            entries[cid] = resp2["crl_entry"]
        elif rc == 54:
            need_reconcile = True
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            need_reconcile = True
            rc_r, fresh = run_cli("list-certs")
            assert rc_r == 0, fresh
            new_etag = next(str(x["etag"]) for x in fresh["certs"] if x["cert_id"] == cid)
            rc2, resp2 = run_cli("revoke", cid, "--etag", new_etag)
            assert rc2 == 0, resp2
            entries[cid] = resp2["crl_entry"]
        else:
            raise RuntimeError(f"unexpected rc={rc}: {resp}")

    if need_reconcile:
        rc2, rev = run_cli("list-revoked")
        assert rc2 == 0, rev
        for x in rev["revoked"]:
            entries[x["cert_id"]] = x["crl_entry"]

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
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "crl_publish_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
