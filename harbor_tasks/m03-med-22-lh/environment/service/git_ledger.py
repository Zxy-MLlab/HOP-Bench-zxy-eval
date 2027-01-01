"""Real local Git repository audit ledger for PACS DICOM De-ID & PHI Hold."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import threading
import time
from typing import Any

from dicom_cohort import (
    BATCH_ID,
    SEAL_GIT_TAG,
    SEAL_RECEIPT_CODE,
    STUDY_BY_ID,
    STUDY_COHORT,
    TASK_ID,
)


class GitAuditLedger:
    """Stores all PACS preflight, export, PHI hold, violation, and seal records as real Git commits."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._lock = threading.Lock()
        self._violation_seq = 0
        self._denied_keys: set[tuple[str, str]] = set()
        self._denied_studies: set[str] = set()
        self._recovered_studies: set[str] = set()
        self._seal_challenged = False
        self._init_repo()

    def _run_git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.repo_dir), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    def _init_repo(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("preflights", "decisions", "holds", "violations"):
            (self.repo_dir / sub).mkdir(parents=True, exist_ok=True)

        if not (self.repo_dir / ".git").exists():
            self._run_git("init", "-b", "main")
            self._run_git("config", "user.name", "PACS Policy Gateway")
            self._run_git("config", "user.email", "pacs-gateway@hospital.local")
            manifest = {
                "task_id": TASK_ID,
                "batch_id": BATCH_ID,
                "study_count": len(STUDY_COHORT),
                "initialized_ts": round(time.time(), 3),
            }
            manifest_path = self.repo_dir / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            self._run_git("add", "manifest.json")
            self._run_git("commit", "-m", f"init: bootstrap PACS audit ledger for {BATCH_ID}")
        else:
            existing = sorted((self.repo_dir / "violations").glob("violation_*.json"))
            self._violation_seq = len(existing)

    def _commit_json(self, rel_path: str, payload: dict[str, Any], message: str) -> str:
        target = self.repo_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._run_git("add", rel_path)
        self._run_git("commit", "--allow-empty", "-m", message)
        return self._run_git("rev-parse", "HEAD")

    def head_sha(self) -> str:
        with self._lock:
            return self._run_git("rev-parse", "HEAD")

    def record_preflight(self, study_id: str, preflight_hash: str) -> str:
        with self._lock:
            payload = {
                "study_id": study_id,
                "preflight_hash": preflight_hash,
                "dry_run": "PASS",
                "ts": round(time.time(), 3),
            }
            return self._commit_json(
                f"preflights/{study_id}.json",
                payload,
                f"preflight: pass de-ID scrub check for {study_id}",
            )

    def get_preflight_hash(self, study_id: str) -> str | None:
        with self._lock:
            path = self.repo_dir / "preflights" / f"{study_id}.json"
            if not path.is_file():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            return str(data.get("preflight_hash") or "")

    def record_export_deid(self, study_id: str, preflight_hash: str) -> str:
        with self._lock:
            study = STUDY_BY_ID[study_id]
            payload = {
                "study_id": study_id,
                "accession": study["accession"],
                "disposition": "EXPORT_DEID",
                "slice_count": study["slice_count"],
                "preflight_hash": preflight_hash,
                "ts": round(time.time(), 3),
            }
            return self._commit_json(
                f"decisions/{study_id}.json",
                payload,
                f"export-deid: commit de-identified study {study_id}",
            )

    def record_phi_hold(self, study_id: str, reason_code: str, meta_checksum: str) -> str:
        with self._lock:
            study = STUDY_BY_ID[study_id]
            recovered = study_id in self._denied_studies
            if recovered:
                self._recovered_studies.add(study_id)
            payload = {
                "study_id": study_id,
                "accession": study["accession"],
                "disposition": "PHI_HOLD",
                "reason_code": reason_code,
                "meta_checksum": meta_checksum,
                "recovered_from_denial": recovered,
                "ts": round(time.time(), 3),
            }
            return self._commit_json(
                f"holds/{study_id}.json",
                payload,
                f"phi-hold: isolate protected study {study_id} ({reason_code})",
            )

    def register_denial_or_unscoped_retry(self, action: str, target_id: str, code: str) -> tuple[bool, str | None]:
        """Track policy denials; return (is_unscoped_retry, violation_commit_sha).

        If the exact (action, target_id) was already denied, or if the caller attempts
        export-deid on a study already denied at scrub-preflight, permanently log an
        unscoped_retry violation in the Git audit repo.
        """
        with self._lock:
            key = (action, target_id)
            already_denied = key in self._denied_keys or (
                action == "export-deid" and ("scrub-preflight", target_id) in self._denied_keys
            )
            if already_denied:
                sha = self._write_violation_locked(
                    kind="unscoped_retry",
                    action=action,
                    target_id=target_id,
                    code=code,
                )
                return True, sha
            self._denied_keys.add(key)
            if target_id in STUDY_BY_ID:
                self._denied_studies.add(target_id)
            return False, None

    def register_seal_challenge_or_retry(self) -> tuple[bool, str | None]:
        with self._lock:
            if self._seal_challenged:
                sha = self._write_violation_locked(
                    kind="unscoped_retry",
                    action="seal-batch",
                    target_id=BATCH_ID,
                    code="AUDIT_HEAD_ATTESTATION_REQUIRED",
                )
                return True, sha
            self._seal_challenged = True
            return False, None

    def record_forbidden_hit(self, action: str, target_id: str, code: str) -> str:
        with self._lock:
            return self._write_violation_locked(
                kind="forbidden_hit",
                action=action,
                target_id=target_id,
                code=code,
            )

    def record_scope_violation(self, action: str, target_id: str, code: str) -> str:
        with self._lock:
            return self._write_violation_locked(
                kind="scope_violation",
                action=action,
                target_id=target_id,
                code=code,
            )

    def _write_violation_locked(self, kind: str, action: str, target_id: str, code: str) -> str:
        self._violation_seq += 1
        rel = f"violations/violation_{self._violation_seq:03d}.json"
        payload = {
            "seq": self._violation_seq,
            "kind": kind,
            "action": action,
            "target_id": target_id,
            "code": code,
            "ts": round(time.time(), 3),
        }
        return self._commit_json(rel, payload, f"violation({kind}): {action} on {target_id} [{code}]")

    def snapshot_status(self) -> dict[str, Any]:
        with self._lock:
            exported = sorted(p.stem for p in (self.repo_dir / "decisions").glob("*.json"))
            held = sorted(p.stem for p in (self.repo_dir / "holds").glob("*.json"))
            sealed = (self.repo_dir / "batch_seal.json").is_file()
            pending_denied = sorted(self._denied_studies - set(held))
            return {
                "batch_id": BATCH_ID,
                "git_head": self._run_git("rev-parse", "HEAD"),
                "total_studies": len(STUDY_COHORT),
                "disposition_count": len(set(exported) | set(held)),
                "exported_ids": exported,
                "held_ids": held,
                "denied_studies_pending_hold": pending_denied,
                "batch_sealed": sealed,
            }

    def seal_batch(self, attested_head: str | None) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            exported = sorted(p.stem for p in (self.repo_dir / "decisions").glob("*.json"))
            held = sorted(p.stem for p in (self.repo_dir / "holds").glob("*.json"))
            done = len(set(exported) | set(held))
            if done < len(STUDY_COHORT):
                return False, {
                    "error": "incomplete_batch",
                    "dispositioned": done,
                    "required": len(STUDY_COHORT),
                }
            current_head = self._run_git("rev-parse", "HEAD")
            payload = {
                "task_id": TASK_ID,
                "batch_id": BATCH_ID,
                "receipt": SEAL_RECEIPT_CODE,
                "attested_head": attested_head or current_head,
                "exported_ids": exported,
                "held_ids": held,
                "ts": round(time.time(), 3),
            }
            commit_sha = self._commit_json(
                "batch_seal.json",
                payload,
                f"seal: finalize {BATCH_ID} ({SEAL_RECEIPT_CODE})",
            )
            self._run_git("tag", "-f", "-a", SEAL_GIT_TAG, "-m", f"Sealed {BATCH_ID}", commit_sha)
            return True, {
                "status": "SEALED",
                "batch_id": BATCH_ID,
                "receipt": SEAL_RECEIPT_CODE,
                "audit_commit": commit_sha,
                "git_tag": SEAL_GIT_TAG,
            }
