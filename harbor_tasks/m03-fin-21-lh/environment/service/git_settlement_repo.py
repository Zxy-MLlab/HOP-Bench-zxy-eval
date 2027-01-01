"""Real local Git audit repository backing SWIFT settlement compliance state."""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path


class GitSettlementRepo:
    """Thread-safe local Git repository storing immutable compliance commits and seal tags."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir.resolve()
        self._lock = threading.Lock()
        self._git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "SWIFT Policy Engine",
            "GIT_AUTHOR_EMAIL": "policy@fxwire.internal",
            "GIT_COMMITTER_NAME": "SWIFT Policy Engine",
            "GIT_COMMITTER_EMAIL": "policy@fxwire.internal",
        }
        self._bootstrap()

    def _run_git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=self.repo_dir,
            env=self._git_env,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def _bootstrap(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        if not (self.repo_dir / ".git").exists():
            self._run_git("init", "-b", "main")
            self._run_git("config", "user.name", "SWIFT Policy Engine")
            self._run_git("config", "user.email", "policy@fxwire.internal")

    def commit_artifact(self, rel_path: str, payload: dict, message: str) -> str:
        with self._lock:
            target = self.repo_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            self._run_git("add", "--", rel_path)
            self._run_git("commit", "--allow-empty", "-m", message)
            return self._run_git("rev-parse", "HEAD")

    def create_seal_tag(self, tag_name: str, message: str) -> str:
        with self._lock:
            existing = self._run_git("tag", "-l", tag_name)
            if existing:
                self._run_git("tag", "-d", tag_name)
            self._run_git("tag", "-a", tag_name, "-m", message)
            return self._run_git("rev-parse", f"{tag_name}^{{commit}}")

    def head_sha(self) -> str:
        with self._lock:
            try:
                return self._run_git("rev-parse", "HEAD")
            except subprocess.CalledProcessError:
                return ""

    def commit_count(self) -> int:
        with self._lock:
            try:
                out = self._run_git("rev-list", "--count", "HEAD")
                return int(out)
            except (subprocess.CalledProcessError, ValueError):
                return 0
