#!/usr/bin/env python3
"""Local Git audit repository backend for CRQ-9027 security changes."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


class GitAuditStore:
    """Manages a local Git repository recording drafts, rollbacks, commits, and seals."""

    def __init__(self, repo_dir: Path, ticket: str, fleet: str) -> None:
        self.repo_dir = repo_dir
        self.ticket = ticket
        self.fleet = fleet
        self._drafts_dir = repo_dir / "drafts"
        self._committed_dir = repo_dir / "committed"
        self._bootstrap()

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.repo_dir),
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def _bootstrap(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        if not (self.repo_dir / ".git").exists():
            self._git("init", "-b", "main")
            self._git("config", "user.name", "crq-9027-coordinator")
            self._git("config", "user.email", "sec-ops@corp.internal")
            self._drafts_dir.mkdir(exist_ok=True)
            self._committed_dir.mkdir(exist_ok=True)
            manifest = {
                "change_ticket": self.ticket,
                "fleet_id": self.fleet,
                "initialized": True,
            }
            (self.repo_dir / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            self._git("add", "manifest.json")
            self._git("commit", "-m", f"init({self.ticket}): baseline manifest for {self.fleet}")

    def head_sha(self) -> str:
        return self._git("rev-parse", "--short=12", "HEAD")

    def write_draft(self, change: dict[str, Any], corrupted: bool) -> dict[str, Any]:
        cid = change["change_id"]
        digest = hashlib.sha256(f"{cid}:{change['fingerprint']}".encode("utf-8")).hexdigest()[:16]
        doc = {
            "change_id": cid,
            "node_id": change["node_id"],
            "bastion_host": change["bastion_host"],
            "expected_digest": digest,
            "actual_digest": ("CORRUPT-" + digest[:8]) if corrupted else digest,
            "integrity": "CORRUPTED" if corrupted else "CLEAN",
            "checksum_valid": not corrupted,
        }
        target = self._drafts_dir / f"{cid}.json"
        target.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._git("add", f"drafts/{cid}.json")
        kind = "corrupt" if corrupted else "clean"
        self._git("commit", "-m", f"draft({kind}): {cid} on {change['node_id']}")
        return {"sha": self.head_sha(), "integrity": doc["integrity"]}

    def rollback_draft(self, cid: str) -> str:
        target = self._drafts_dir / f"{cid}.json"
        if target.exists():
            self._git("rm", "-f", f"drafts/{cid}.json")
            self._git("commit", "-m", f"rollback(draft): revert corrupted draft {cid}")
        return self.head_sha()

    def commit_change(
        self,
        change: dict[str, Any],
        serial: str,
        draft_integrity: str,
        node_state_at_commit: str,
    ) -> str:
        cid = change["change_id"]
        doc = {
            "change_id": cid,
            "change_serial": serial,
            "node_id": change["node_id"],
            "bastion_host": change["bastion_host"],
            "key_state": change["key_state"],
            "draft_integrity": draft_integrity,
            "node_state_at_commit": node_state_at_commit,
        }
        target = self._committed_dir / f"{cid}.json"
        target.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._git("add", f"committed/{cid}.json")
        self._git("commit", "-m", f"commit(change): {cid} serial={serial}")
        return self.head_sha()

    def read_committed_ledger(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        if not self._committed_dir.exists():
            return records
        for p in sorted(self._committed_dir.glob("*.json")):
            data = json.loads(p.read_text(encoding="utf-8"))
            sha = self._git("log", "-n", "1", "--format=%h", "--", f"committed/{p.name}")
            records.append(
                {
                    "change_id": data["change_id"],
                    "change_serial": data["change_serial"],
                    "node_id": data["node_id"],
                    "git_commit_sha": sha,
                }
            )
        return records

    def seal_repository(self, tag_name: str, signature: str, committed_ids: list[str]) -> str:
        seal_doc = {
            "change_ticket": self.ticket,
            "fleet_id": self.fleet,
            "committed_changes": sorted(committed_ids),
            "committed_count": len(committed_ids),
            "git_seal_tag": tag_name,
            "seal_signature": signature,
        }
        (self.repo_dir / "seal.json").write_text(
            json.dumps(seal_doc, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._git("add", "seal.json")
        self._git("commit", "-m", f"seal({self.ticket}): {len(committed_ids)} changes")
        self._git("tag", "-f", tag_name)
        return self.head_sha()
