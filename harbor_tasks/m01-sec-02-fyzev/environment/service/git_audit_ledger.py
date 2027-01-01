#!/usr/bin/env python3
"""Local Git audit repository backend for SOC containment wave seals."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SealCommitRecord:
    tag: str
    commit_sha: str
    rel_file: str


class GitAuditLedger:
    """Maintains a real local Git repository recording wave and final seals."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir

    def _run_git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.repo_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout.strip()

    def ensure_initialized(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        if (self.repo_dir / ".git").exists():
            return
        self._run_git("init", "-b", "main")
        self._run_git("config", "user.name", "SOC Containment Daemon")
        self._run_git("config", "user.email", "soc-audit@idgov.local")
        manifest = self.repo_dir / "MANIFEST.json"
        manifest.write_text(
            json.dumps(
                {
                    "ledger": "m01-sec-02-fyzev-containment",
                    "quota_cap": 36000,
                    "waves": 4,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        self._run_git("add", "MANIFEST.json")
        self._run_git("commit", "-m", "init: initialize SOC containment audit ledger")

    def commit_snapshot(
        self,
        rel_path: str,
        payload: dict[str, Any],
        commit_message: str,
        tag_name: str,
    ) -> SealCommitRecord:
        self.ensure_initialized()
        target = self.repo_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._run_git("add", rel_path)
        self._run_git("commit", "--allow-empty", "-m", commit_message)
        self._run_git("tag", "-f", tag_name)
        sha = self._run_git("rev-parse", tag_name)
        return SealCommitRecord(tag=tag_name, commit_sha=sha, rel_file=rel_path)

    def list_tags(self) -> dict[str, str]:
        if not (self.repo_dir / ".git").exists():
            return {}
        raw = self._run_git("tag", "-l")
        result: dict[str, str] = {}
        for tag in [line.strip() for line in raw.splitlines() if line.strip()]:
            result[tag] = self._run_git("rev-parse", tag)
        return result
