#!/usr/bin/env python3
"""Git-backed immutable audit ledger for clearing correction batch CLR-CORR-2026-07."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


class GitAuditLedger:
    """Manages a local Git repository recording clearing drafts, reverts, settlements, and seals."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = Path(repo_dir)
        self.records_dir = self.repo_dir / "records"
        self.draft_file = self.repo_dir / "staged_draft.json"
        self.reconcile_file = self.repo_dir / "reconcile_snapshot.json"

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.repo_dir),
            capture_output=True,
            text=True,
            check=check,
        )

    def initialize(self, batch_id: str, seed_corrupted_draft: bool) -> dict[str, Any]:
        """Initialize the Git audit repo and optionally plant a crashed shift's corrupted draft."""
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        self.records_dir.mkdir(parents=True, exist_ok=True)

        if not (self.repo_dir / ".git").exists():
            self._git("init", "-b", "main")
            self._git("config", "user.name", "Clearing Ledger Daemon")
            self._git("config", "user.email", "ledger@clearing.internal")
            genesis = {
                "batch_id": batch_id,
                "commit_type": "genesis",
                "integrity": "VALID",
                "note": "Opening balance snapshot before overnight clearing shift.",
            }
            (self.repo_dir / "genesis.json").write_text(
                json.dumps(genesis, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            self._git("add", "genesis.json")
            self._git("commit", "-m", f"genesis: open clearing batch {batch_id}")

        genesis_sha = self.head_sha()
        corrupted_sha = None
        if seed_corrupted_draft:
            draft_payload = {
                "batch_id": batch_id,
                "commit_type": "corrupted_draft",
                "integrity": "CHECKSUM_MISMATCH",
                "worker": "node-east-07",
                "partial_entries": ["CLR-01:TRUNCATED", "CLR-02:UNBALANCED"],
                "expected_checksum": "sha256:9f84c2e100000000",
                "actual_checksum": "sha256:deadbeef00000000",
            }
            self.draft_file.write_text(
                json.dumps(draft_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            self._git("add", "staged_draft.json")
            self._git(
                "commit",
                "-m",
                f"corrupted_draft: interrupted partial write for {batch_id} [CHECKSUM_MISMATCH]",
            )
            corrupted_sha = self.head_sha()

        return {
            "genesis_sha": genesis_sha,
            "corrupted_draft_sha": corrupted_sha,
            "head_sha": self.head_sha(),
        }

    def head_sha(self) -> str:
        return self._git("rev-parse", "--short=12", "HEAD").stdout.strip()

    def list_commits(self) -> list[dict[str, Any]]:
        out = self._git("log", "--format=%h|%s", "-n", "50").stdout.strip()
        commits: list[dict[str, Any]] = []
        if not out:
            return commits
        for line in out.splitlines():
            sha, _, subject = line.partition("|")
            ctype = "unknown"
            integrity = "VALID"
            if subject.startswith("genesis:"):
                ctype = "genesis"
            elif subject.startswith("corrupted_draft:"):
                ctype = "corrupted_draft"
                integrity = "CHECKSUM_MISMATCH"
            elif subject.startswith("Revert ") or subject.startswith("rollback:"):
                ctype = "draft_rollback"
            elif subject.startswith("settle:"):
                ctype = "settlement"
            elif subject.startswith("hold:"):
                ctype = "hold"
            elif subject.startswith("reconcile:"):
                ctype = "reconcile"
            commits.append(
                {
                    "sha": sha,
                    "subject": subject,
                    "commit_type": ctype,
                    "integrity": integrity,
                }
            )
        return commits

    def revert_draft(self, target_sha: str) -> dict[str, Any]:
        """Revert the corrupted draft commit using git revert."""
        full = self._git("rev-parse", "--short=12", target_sha, check=False)
        if full.returncode != 0:
            raise ValueError(f"unknown_commit:{target_sha}")
        resolved = full.stdout.strip()
        res = self._git("revert", "--no-edit", resolved, check=False)
        if res.returncode != 0:
            self._git("revert", "--abort", check=False)
            raise RuntimeError(f"git_revert_failed:{res.stderr.strip()}")
        return {
            "reverted_sha": resolved,
            "rollback_commit_sha": self.head_sha(),
        }

    def commit_settlement(
        self,
        item_id: str,
        gross: int,
        fee_pct: int,
        fee: int,
        net: int,
        rev: int,
        duplicate_seq: int = 1,
    ) -> str:
        fname = f"{item_id}.json" if duplicate_seq == 1 else f"{item_id}_dup{duplicate_seq}.json"
        rec_path = self.records_dir / fname
        payload = {
            "item_id": item_id,
            "action": "SETTLED",
            "gross": gross,
            "fee_pct": fee_pct,
            "fee": fee,
            "net": net,
            "rev": rev,
            "seq": duplicate_seq,
        }
        rec_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._git("add", str(rec_path.relative_to(self.repo_dir)))
        self._git("commit", "-m", f"settle: {item_id} net={net} fee_pct={fee_pct} rev={rev}")
        return self.head_sha()

    def commit_hold(self, item_id: str, reason: str = "frozen_account") -> str:
        rec_path = self.records_dir / f"{item_id}_hold.json"
        payload = {"item_id": item_id, "action": "HELD", "reason": reason}
        rec_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._git("add", str(rec_path.relative_to(self.repo_dir)))
        self._git("commit", "-m", f"hold: {item_id} ({reason})")
        return self.head_sha()

    def commit_reconcile(
        self,
        batch_id: str,
        settled_items: dict[str, dict[str, int]],
        held_items: list[str],
    ) -> tuple[str, str]:
        canonical = {
            "batch_id": batch_id,
            "held_items": sorted(held_items),
            "settled_items": {k: settled_items[k] for k in sorted(settled_items)},
        }
        raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()[:16]
        snapshot = {**canonical, "reconcile_digest": digest}
        self.reconcile_file.write_text(
            json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        self._git("add", "reconcile_snapshot.json")
        self._git("commit", "-m", f"reconcile: {batch_id} digest={digest}")
        return self.head_sha(), digest

    def tag_seal(self, tag_name: str, seal_code: str) -> str:
        self._git("tag", "-f", "-a", tag_name, "-m", f"seal={seal_code}")
        return self.head_sha()

    def has_tag(self, tag_name: str) -> bool:
        out = self._git("tag", "--list", tag_name, check=False).stdout.strip()
        return out == tag_name
