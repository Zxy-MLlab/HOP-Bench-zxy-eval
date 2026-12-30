"""Command-pattern domain executors and state archive for container waivers (m04-sec-13-lh)."""
from __future__ import annotations

import abc
import json
import threading
import time
from pathlib import Path
from typing import Any

import img_seed


class WaiverArchive:
    """Thread-safe persistence layer for sprint acknowledgements, verifications, and audit log."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self._state_root = state_dir
        self._audit_log = log_dir / "img_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = 0
        self._acks: dict[str, str] = {}
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

    def _write_json(self, rel_name: str, obj: dict[str, Any]) -> None:
        (self._state_root / rel_name).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")

    def write_audit(self, verb: str, path: str, code: int, body: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._seq += 1
            record = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": verb,
                "path": path,
                "status": code,
                "req": body,
            }
            with self._audit_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")

    def persist_ack(self, sprint: str, waiver_id: str) -> None:
        with self._lock:
            self._acks[sprint] = waiver_id
            self._write_json("sprint_acks.json", dict(self._acks))

    def persist_verification(self, exposure: int, active_repos: list[str]) -> None:
        with self._lock:
            self._write_json(
                "waiver_verify.json",
                {
                    "verified": True,
                    "total_waiver_exposure": int(exposure),
                    "active_repos": sorted(active_repos),
                },
            )

    def persist_seal(self, exposure: int) -> str:
        with self._lock:
            self._write_json(
                "audit_seal.json",
                {
                    "sealed": True,
                    "total_waiver_exposure": int(exposure),
                    "audit_seal": img_seed.AUDIT_SEAL,
                },
            )
            return img_seed.AUDIT_SEAL


class ImgCommand(abc.ABC):
    @abc.abstractmethod
    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        raise NotImplementedError


class HealthCheckCommand(ImgCommand):
    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        return 200, {"ok": True}


class FetchPolicyCommand(ImgCommand):
    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        return 200, {"layer_weight": img_seed.LAYER_WEIGHT, "sprints": list(img_seed.SPRINTS)}


class ListReposCommand(ImgCommand):
    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        return 200, {"repos": list(img_seed.REPOS)}


class StreamSprintCommand(ImgCommand):
    def __init__(self, sprint_code: str) -> None:
        self._sprint = sprint_code.upper()

    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        if self._sprint not in img_seed.SPRINTS:
            return 404, {"error": "unknown_sprint"}
        pos_idx = img_seed.SPRINTS.index(self._sprint)
        lower_sp = self._sprint.lower()
        events: list[dict[str, Any]] = []
        for n in range(1, 261):
            events.append(
                {
                    "tag": "SBOM_SCAN_NOMINAL",
                    "sprint": self._sprint,
                    "seq": n,
                    "scanner": f"trivy-runner-{lower_sp}-{(n % 8) + 1:02d}",
                    "detail": (
                        f"[{self._sprint} Multi-Cloud SBOM Sweep #{n:03d}] Verified Cosign signature digest and "
                        f"OCI layer manifest #{n % 19} across registry mirror; zero critical CVE waiver "
                        f"extension, base-layer regression, or repository retirement event detected."
                    ),
                }
            )
        events.insert(118 + pos_idx * 8, dict(img_seed.DIRECTIVES[self._sprint]))
        return 200, {"sprint": self._sprint, "event_count": len(events), "events": events}


class AckSprintCommand(ImgCommand):
    def __init__(self, sprint_code: str, payload: dict[str, Any]) -> None:
        self._sprint = sprint_code.upper()
        self._waiver_id = str(payload.get("waiver_id", ""))

    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        if self._sprint not in img_seed.SPRINTS:
            return 404, {"error": "unknown_sprint"}
        archive.persist_ack(self._sprint, self._waiver_id)
        return 200, {"sprint": self._sprint, "acked": True}


class VerifyWaiversCommand(ImgCommand):
    def __init__(self, payload: dict[str, Any]) -> None:
        self._exposure = int(payload.get("total_waiver_exposure", -1))
        self._active = list(payload.get("active_repos") or [])

    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        archive.persist_verification(self._exposure, self._active)
        return 200, {"status": "VERIFIED"}


class SealAuditCommand(ImgCommand):
    def __init__(self, payload: dict[str, Any]) -> None:
        self._exposure = int(payload.get("total_waiver_exposure", -1))

    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        seal = archive.persist_seal(self._exposure)
        return 200, {"status": "SEALED", "audit_seal": seal}


class NotFoundCommand(ImgCommand):
    def execute(self, archive: WaiverArchive) -> tuple[int, dict[str, Any]]:
        return 404, {"error": "not_found"}


def resolve_command(method: str, path: str, body: dict[str, Any] | None) -> ImgCommand:
    data = body or {}
    if method == "GET":
        static_map: dict[str, type[ImgCommand]] = {
            "/health": HealthCheckCommand,
            "/api/img/policy": FetchPolicyCommand,
            "/api/img/repos": ListReposCommand,
        }
        cmd_cls = static_map.get(path)
        if cmd_cls is not None:
            return cmd_cls()
        if path.startswith("/api/img/sprint/"):
            return StreamSprintCommand(path.rsplit("/", 1)[-1])
    elif method == "POST":
        if path.startswith("/api/img/ack/"):
            return AckSprintCommand(path.rsplit("/", 1)[-1], data)
        if path == "/api/img/verify-waivers":
            return VerifyWaiversCommand(data)
        if path == "/api/img/seal":
            return SealAuditCommand(data)
    return NotFoundCommand()
