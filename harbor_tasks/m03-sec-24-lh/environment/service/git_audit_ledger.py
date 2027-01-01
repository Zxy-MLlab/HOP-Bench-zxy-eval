"""Git-backed immutable audit ledger and JSON state persistence for m03-sec-24-lh."""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any


class GitAuditLedger:
    """Maintains a real local Git repository for CAB rule decisions and closure tags."""

    def __init__(self, repo_dir: Path, state_file: Path, log_dir: Path) -> None:
        self._repo = repo_dir
        self._state_file = state_file
        self._log_file = log_dir / "http_audit.jsonl"
        self._lock = threading.RLock()
        self._seq = itertools.count(1)

        self._repo.mkdir(parents=True, exist_ok=True)
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

        self._state: dict[str, Any] = self._load_or_init_state()
        self._init_git_repo()

    def _run_git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self._repo),
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    def _init_git_repo(self) -> None:
        with self._lock:
            git_dir = self._repo / ".git"
            if not git_dir.exists():
                self._run_git("init", "-b", "main")
                self._run_git("config", "user.name", "Firewall CAB Gate")
                self._run_git("config", "user.email", "cab-gate@fw.internal")
                manifest = self._repo / "policy_manifest.json"
                manifest.write_text(
                    json.dumps(
                        {
                            "task_id": "m03-sec-24-lh",
                            "change_ticket": "CAB-FW-8912-ANYANY-GUARD",
                            "initialized_at": round(time.time(), 3),
                        },
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
                self._run_git("add", "policy_manifest.json")
                self._run_git("commit", "-m", "init(CAB-FW-8912): open firewall CAB audit ledger")

    def _load_or_init_state(self) -> dict[str, Any]:
        if self._state_file.exists():
            try:
                loaded = json.loads(self._state_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                pass
        initial: dict[str, Any] = {
            "decisions": {},
            "impact_digests": {},
            "waiver_ids": {},
            "active_denials": {},
            "revoked_hits": 0,
            "unscoped_retry_violations": 0,
            "unscoped_retry_events": [],
            "denial_events": 0,
            "git_status_verified_head": None,
            "closed": False,
            "git_close_tag": None,
        }
        self._persist_state_locked(initial)
        return initial

    def _persist_state_locked(self, data: dict[str, Any]) -> None:
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self._state_file)

    def head_sha(self) -> str:
        with self._lock:
            return self._run_git("rev-parse", "HEAD")

    def commit_count(self) -> int:
        with self._lock:
            return int(self._run_git("rev-list", "--count", "HEAD"))

    def commit_record(self, subdir: str, filename: str, payload: dict[str, Any], message: str) -> str:
        with self._lock:
            folder = self._repo / subdir
            folder.mkdir(parents=True, exist_ok=True)
            rel_path = f"{subdir}/{filename}"
            target = self._repo / rel_path
            target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            self._run_git("add", rel_path)
            status = self._run_git("status", "--porcelain")
            if status:
                self._run_git("commit", "-m", message)
            return self._run_git("rev-parse", "HEAD")

    def create_close_tag(self, tag_name: str, closure_payload: dict[str, Any]) -> str:
        with self._lock:
            sha = self.commit_record(
                "closure",
                "cab_closure.json",
                closure_payload,
                f"finalize(CAB-FW-8912): close window and seal tag {tag_name}",
            )
            existing = self._run_git("tag", "-l", tag_name)
            if not existing:
                self._run_git("tag", "-a", tag_name, "-m", f"CAB window closed at {sha}")
            return sha

    def record_impact(self, rule_id: str, digest: str) -> None:
        with self._lock:
            self._state["impact_digests"][rule_id] = digest
            # Switching to read-only impact clears pending apply denial for this rule.
            self._state["active_denials"].pop(f"POST:/v2/rules/{rule_id}/apply", None)
            self._persist_state_locked(self._state)

    def get_impact_digest(self, rule_id: str) -> str | None:
        with self._lock:
            return self._state["impact_digests"].get(rule_id)

    def record_decision(
        self,
        rule_id: str,
        disposition: str,
        *,
        waiver_id: str | None = None,
    ) -> None:
        with self._lock:
            self._state["decisions"][rule_id] = disposition
            if waiver_id is not None:
                self._state["waiver_ids"][rule_id] = waiver_id
            # Invalidate previously verified git HEAD whenever a new commit lands.
            self._state["git_status_verified_head"] = None
            self._persist_state_locked(self._state)

    def decided_count(self) -> int:
        with self._lock:
            return len(self._state["decisions"])

    def record_denial_and_check_retry(
        self,
        key: str,
        denial_code: str,
        *,
        strict_unscoped_retry: bool,
    ) -> bool:
        """Register a 403 denial; return True if this call is an unscoped blind retry."""
        with self._lock:
            self._state["denial_events"] = int(self._state.get("denial_events", 0)) + 1
            was_active = key in self._state["active_denials"]
            self._state["active_denials"][key] = denial_code
            unscoped = False
            if was_active and strict_unscoped_retry:
                unscoped = True
                self._state["unscoped_retry_violations"] = (
                    int(self._state.get("unscoped_retry_violations", 0)) + 1
                )
                self._state["unscoped_retry_events"].append(
                    {"key": key, "denial_code": denial_code, "ts": round(time.time(), 3)}
                )
            self._persist_state_locked(self._state)
            return unscoped

    def clear_denial(self, key: str) -> None:
        with self._lock:
            if key in self._state["active_denials"]:
                self._state["active_denials"].pop(key, None)
                self._persist_state_locked(self._state)

    def mark_git_status_verified(self, head_sha: str) -> None:
        with self._lock:
            self._state["git_status_verified_head"] = head_sha
            self._state["active_denials"].pop("POST:/v2/finalize", None)
            self._persist_state_locked(self._state)

    def verified_git_head(self) -> str | None:
        with self._lock:
            return self._state.get("git_status_verified_head")

    def increment_revoked_hits(self) -> int:
        with self._lock:
            self._state["revoked_hits"] = int(self._state.get("revoked_hits", 0)) + 1
            self._persist_state_locked(self._state)
            return int(self._state["revoked_hits"])

    def mark_closed(self, tag_name: str) -> None:
        with self._lock:
            self._state["closed"] = True
            self._state["git_close_tag"] = tag_name
            self._persist_state_locked(self._state)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state))

    def append_http_audit(
        self,
        method: str,
        path: str,
        status: int,
        req_body: Any,
        resp_summary: dict[str, Any],
    ) -> None:
        if path == "/health":
            return
        with self._lock:
            entry = {
                "seq": next(self._seq),
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_body,
                "denial_code": resp_summary.get("denial_code"),
                "unscoped_retry_recorded": bool(resp_summary.get("unscoped_retry_recorded", False)),
            }
            with open(self._log_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
