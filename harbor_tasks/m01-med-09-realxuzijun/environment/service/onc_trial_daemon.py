#!/usr/bin/env python3
"""HTTP + Git-Audit-Repo Oncology Phase III Trial Screening Service (ONC-PH3-2026-09)."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROTOCOL_ID = "ONC-PH3-2026-09"
TOTAL_ROUNDS = 5
CALL_BUDGET = 110
TARGET_ACCRUAL = 12
GIT_SEAL_TAG = f"seal-{PROTOCOL_ID}"

STRATA_TARGETS: dict[str, int] = {
    "EGFR-EX19": 4,
    "ALK-FUS": 3,
    "KRAS-G12C": 3,
    "HER2-LOW": 2,
}


@dataclass(frozen=True)
class AmendmentSpec:
    version: str
    effective_round: int
    summary: str
    max_ecog: int
    min_egfr: int
    max_bilirubin_uln: float
    min_ctdna_vaf_pct: float
    max_prior_lines: int
    prohibited_flags: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "effective_round": self.effective_round,
            "summary": self.summary,
            "max_ecog": self.max_ecog,
            "min_egfr": self.min_egfr,
            "max_bilirubin_uln": self.max_bilirubin_uln,
            "min_ctdna_vaf_pct": self.min_ctdna_vaf_pct,
            "max_prior_lines": self.max_prior_lines,
            "prohibited_flags": list(self.prohibited_flags),
        }


@dataclass(frozen=True)
class ScreeningCandidate:
    subject_id: str
    round_num: int
    stratum: str
    pool: str
    ecog: int
    egfr_ml_min: int
    bilirubin_uln: float
    ctdna_vaf_pct: float
    prior_lines: int
    contraindications: tuple[str, ...] = field(default_factory=tuple)

    def packet_dict(self) -> dict[str, Any]:
        return {
            "subject_id": self.subject_id,
            "round_num": self.round_num,
            "stratum": self.stratum,
            "pool": self.pool,
            "ecog": self.ecog,
            "egfr_ml_min": self.egfr_ml_min,
            "bilirubin_uln": self.bilirubin_uln,
            "ctdna_vaf_pct": self.ctdna_vaf_pct,
            "prior_lines": self.prior_lines,
            "contraindications": list(self.contraindications),
        }


@dataclass(frozen=True)
class RescreenUpdate:
    rescreen_id: str
    round_num: int
    subject_id: str
    updated_field: str
    updated_value: int | float
    lab_note: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "rescreen_id": self.rescreen_id,
            "round_num": self.round_num,
            "subject_id": self.subject_id,
            "updated_field": self.updated_field,
            "updated_value": self.updated_value,
            "lab_note": self.lab_note,
        }


@dataclass(frozen=True)
class CentralQcAlert:
    alert_id: str
    round_num: int
    subject_id: str
    updated_field: str
    updated_value: float
    note: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "round_num": self.round_num,
            "subject_id": self.subject_id,
            "updated_field": self.updated_field,
            "updated_value": self.updated_value,
            "note": self.note,
        }


AMENDMENTS: dict[str, AmendmentSpec] = {
    "AMEND-1": AmendmentSpec(
        version="AMEND-1",
        effective_round=1,
        summary="Initial Phase III baseline inclusion/exclusion criteria.",
        max_ecog=2,
        min_egfr=45,
        max_bilirubin_uln=1.8,
        min_ctdna_vaf_pct=0.5,
        max_prior_lines=3,
        prohibited_flags=("ACTIVE_CNS_METS", "QT_PROLONGATION"),
    ),
    "AMEND-2": AmendmentSpec(
        version="AMEND-2",
        effective_round=3,
        summary="DSMB safety amendment: tighten ECOG<=1, eGFR>=55, prohibit LIVE_VACCINE_14D.",
        max_ecog=1,
        min_egfr=55,
        max_bilirubin_uln=1.8,
        min_ctdna_vaf_pct=0.5,
        max_prior_lines=3,
        prohibited_flags=("ACTIVE_CNS_METS", "QT_PROLONGATION", "LIVE_VACCINE_14D"),
    ),
    "AMEND-3": AmendmentSpec(
        version="AMEND-3",
        effective_round=4,
        summary="IRB central-lab amendment: tighten bilirubin<=1.5, ctDNA VAF>=0.8%, prior_lines<=2.",
        max_ecog=1,
        min_egfr=55,
        max_bilirubin_uln=1.5,
        min_ctdna_vaf_pct=0.8,
        max_prior_lines=2,
        prohibited_flags=("ACTIVE_CNS_METS", "QT_PROLONGATION", "LIVE_VACCINE_14D"),
    ),
}

ROUND_AMENDMENT: dict[int, str] = {
    1: "AMEND-1",
    2: "AMEND-1",
    3: "AMEND-2",
    4: "AMEND-3",
    5: "AMEND-3",
}

CANDIDATES: tuple[ScreeningCandidate, ...] = (
    # Round 1
    ScreeningCandidate("SUBJ-101", 1, "EGFR-EX19", "PRIMARY", 1, 68, 1.0, 1.4, 1, ()),
    ScreeningCandidate("SUBJ-102", 1, "EGFR-EX19", "PRIMARY", 2, 71, 1.7, 1.8, 2, ()),
    ScreeningCandidate("SUBJ-103", 1, "EGFR-EX19", "PRIMARY", 1, 62, 1.1, 1.2, 1, ("ACTIVE_CNS_METS",)),
    ScreeningCandidate("SUBJ-104", 1, "ALK-FUS", "PRIMARY", 0, 48, 1.1, 0.9, 1, ()),
    ScreeningCandidate("SUBJ-105", 1, "KRAS-G12C", "PRIMARY", 1, 74, 1.6, 1.1, 2, ()),
    ScreeningCandidate("SUBJ-106", 1, "KRAS-G12C", "PRIMARY", 1, 65, 1.0, 0.3, 1, ()),
    ScreeningCandidate("SUBJ-107", 1, "HER2-LOW", "PRIMARY", 0, 80, 0.8, 0.7, 1, ()),
    ScreeningCandidate("SUBJ-108", 1, "HER2-LOW", "PRIMARY", 1, 66, 1.0, 1.5, 2, ()),
    # Round 2
    ScreeningCandidate("SUBJ-201", 2, "EGFR-EX19", "PRIMARY", 1, 70, 1.1, 1.6, 1, ()),
    ScreeningCandidate("SUBJ-202", 2, "EGFR-EX19", "PRIMARY", 0, 64, 0.9, 1.2, 3, ()),
    ScreeningCandidate("SUBJ-203", 2, "ALK-FUS", "PRIMARY", 1, 60, 1.2, 1.3, 1, ()),
    ScreeningCandidate("SUBJ-204", 2, "ALK-FUS", "PRIMARY", 0, 72, 1.0, 1.0, 2, ()),
    ScreeningCandidate("SUBJ-205", 2, "KRAS-G12C", "PRIMARY", 1, 50, 1.0, 1.4, 1, ()),
    ScreeningCandidate("SUBJ-206", 2, "KRAS-G12C", "PRIMARY", 1, 68, 1.0, 1.1, 1, ("QT_PROLONGATION",)),
    # Round 3
    ScreeningCandidate("SUBJ-301", 3, "EGFR-EX19", "STANDBY", 1, 75, 1.1, 1.7, 1, ()),
    ScreeningCandidate("SUBJ-302", 3, "ALK-FUS", "STANDBY", 0, 78, 0.9, 1.2, 1, ("LIVE_VACCINE_14D",)),
    ScreeningCandidate("SUBJ-303", 3, "ALK-FUS", "STANDBY", 1, 67, 1.0, 1.5, 2, ()),
    ScreeningCandidate("SUBJ-304", 3, "KRAS-G12C", "STANDBY", 2, 70, 1.0, 1.3, 1, ()),
    ScreeningCandidate("SUBJ-305", 3, "KRAS-G12C", "STANDBY", 0, 69, 1.2, 1.6, 1, ()),
    # Round 4
    ScreeningCandidate("SUBJ-401", 4, "EGFR-EX19", "STANDBY", 0, 76, 1.1, 1.9, 1, ()),
    ScreeningCandidate("SUBJ-402", 4, "KRAS-G12C", "STANDBY", 1, 62, 1.3, 1.2, 2, ()),
    ScreeningCandidate("SUBJ-403", 4, "HER2-LOW", "STANDBY", 1, 71, 1.2, 1.1, 1, ()),
    # Round 5
    ScreeningCandidate("SUBJ-501", 5, "KRAS-G12C", "STANDBY", 1, 73, 1.6, 1.4, 1, ()),
    ScreeningCandidate("SUBJ-502", 5, "KRAS-G12C", "STANDBY", 0, 77, 1.1, 1.5, 1, ()),
)

CANDIDATE_MAP: dict[str, ScreeningCandidate] = {c.subject_id: c for c in CANDIDATES}

RESCREENS: tuple[RescreenUpdate, ...] = (
    RescreenUpdate(
        rescreen_id="RESCR-401",
        round_num=4,
        subject_id="SUBJ-205",
        updated_field="egfr_ml_min",
        updated_value=63,
        lab_note="Repeat renal panel confirms eGFR 63 mL/min; all other baseline labs unchanged.",
    ),
    RescreenUpdate(
        rescreen_id="RESCR-402",
        round_num=4,
        subject_id="SUBJ-102",
        updated_field="ecog",
        updated_value=1,
        lab_note="Repeat clinical exam confirms ECOG 1; all other baseline labs unchanged.",
    ),
)

RESCREEN_MAP: dict[str, RescreenUpdate] = {r.rescreen_id: r for r in RESCREENS}

QC_ALERTS: tuple[CentralQcAlert, ...] = (
    CentralQcAlert(
        alert_id="QC-501",
        round_num=5,
        subject_id="SUBJ-402",
        updated_field="ctdna_vaf_pct",
        updated_value=0.6,
        note="Central pathology NGS re-assay revised ctDNA VAF to 0.6%.",
    ),
)


def evaluate_eligibility(profile: dict[str, Any], spec: AmendmentSpec) -> tuple[bool, str | None]:
    flags = set(profile.get("contraindications") or [])
    if flags & set(spec.prohibited_flags):
        return False, "CONTRAINDICATION"
    if int(profile["ecog"]) > spec.max_ecog:
        return False, "ECOG_EXCEEDED"
    if int(profile["egfr_ml_min"]) < spec.min_egfr:
        return False, "RENAL_EGFR_LOW"
    if float(profile["bilirubin_uln"]) > spec.max_bilirubin_uln:
        return False, "HEPATIC_BILI_HIGH"
    if float(profile["ctdna_vaf_pct"]) < spec.min_ctdna_vaf_pct:
        return False, "CTDNA_VAF_LOW"
    if int(profile["prior_lines"]) > spec.max_prior_lines:
        return False, "PRIOR_LINES_EXCEEDED"
    return True, None


class GitAuditLedger:
    """Private Git repository recording protocol amendments, round seals, and final lock."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "ONC-PH3-AuditBot",
            "GIT_AUTHOR_EMAIL": "audit@onc-ph3-2026-09.local",
            "GIT_COMMITTER_NAME": "ONC-PH3-AuditBot",
            "GIT_COMMITTER_EMAIL": "audit@onc-ph3-2026-09.local",
        }
        self._ensure_initialized()

    def _run_git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.repo_dir),
            env=self._git_env,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def _ensure_initialized(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        if not (self.repo_dir / ".git").exists():
            self._run_git("init", "-b", "main")
            self._run_git("config", "user.name", "ONC-PH3-AuditBot")
            self._run_git("config", "user.email", "audit@onc-ph3-2026-09.local")
            manifest = {
                "protocol_id": PROTOCOL_ID,
                "initial_amendment": "AMEND-1",
                "strata_targets": STRATA_TARGETS,
                "target_accrual": TARGET_ACCRUAL,
                "total_rounds": TOTAL_ROUNDS,
            }
            self._write_json("manifest.json", manifest)
            self._write_json("protocol.json", AMENDMENTS["AMEND-1"].as_dict())
            self._run_git("add", ".")
            self._run_git("commit", "-m", f"init: bootstrap {PROTOCOL_ID} under AMEND-1")

    def _write_json(self, rel_path: str, payload: Any) -> None:
        target = self.repo_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def commit_snapshot(self, files: dict[str, Any], message: str, tag: str | None = None) -> str:
        for rel, payload in files.items():
            self._write_json(rel, payload)
        self._run_git("add", ".")
        status = self._run_git("status", "--porcelain")
        if status:
            self._run_git("commit", "-m", message)
        sha = self._run_git("rev-parse", "HEAD")
        if tag:
            existing = self._run_git("tag", "-l", tag)
            if not existing:
                self._run_git("tag", "-a", tag, "-m", f"Final lock for {PROTOCOL_ID}")
        return sha

    def log_summary(self) -> list[dict[str, str]]:
        out = self._run_git("log", "--pretty=format:%H|%s", "-n", "25")
        entries: list[dict[str, str]] = []
        for line in out.splitlines():
            if "|" in line:
                sha, subject = line.split("|", 1)
                entries.append({"commit": sha[:12], "message": subject})
        return entries


class OncologyAccrualEngine:
    """5-round Phase III oncology accrual state machine with No-Replay and Silent-Commit."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.state_path = state_dir / "state.json"
        self.audit_log_path = log_dir / "trial_audit.jsonl"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.git_ledger = GitAuditLedger(state_dir / "audit_repo")
        self.lock = threading.Lock()
        self.state = self._load_or_init_state()

    @staticmethod
    def _env_flag(name: str, default: bool) -> bool:
        val = os.environ.get(name)
        if val is None:
            return default
        return val.strip().lower() not in ("0", "false", "no", "off")

    @property
    def single_stage(self) -> bool:
        return self._env_flag("HOP_M01_SINGLE_STAGE", False)

    @property
    def silent_commit(self) -> bool:
        return self._env_flag("HOP_M01_SILENT_COMMIT", True)

    @property
    def no_replay(self) -> bool:
        return self._env_flag("HOP_M01_NO_REPLAY", True)

    @property
    def transient_busy_enabled(self) -> bool:
        return self._env_flag("HOP_M01_TRANSIENT_BUSY", True)

    def _gate_dir(self) -> Path:
        return Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

    def _is_stage_held(self, next_round: int) -> bool:
        if self.single_stage:
            return False
        return (self._gate_dir() / f"hold_stage{next_round}").exists()

    def _load_or_init_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        initial: dict[str, Any] = {
            "protocol_id": PROTOCOL_ID,
            "current_round": 1,
            "active_amendment": "AMEND-1",
            "acknowledged_amendments": ["AMEND-1"],
            "sealed_rounds": [],
            "r1_sealed": False,
            "r2_sealed": False,
            "r3_sealed": False,
            "r4_sealed": False,
            "r5_sealed": False,
            "converged": False,
            "locked": False,
            "calls_used": 0,
            "call_budget": CALL_BUDGET,
            "budget_exceeded": False,
            "seq": 0,
            "r2_busy_injected": False,
            "subject_status": {},
            "subject_enrolled_round": {},
            "subject_profiles": {c.subject_id: c.packet_dict() for c in CANDIDATES},
            "withdrawals": [],
            "rescreens_done": {},
            "audit_defects": [],
            "final_lock_payload": None,
            "enrollment_digest": "",
        }
        self._persist_state(initial)
        return initial

    def _persist_state(self, st: dict[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def _write_audit(self, entry: dict[str, Any]) -> None:
        with self.audit_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def _record_defect(self, code: str, detail: dict[str, Any]) -> None:
        self.state["audit_defects"].append(
            {
                "round": self.state["current_round"],
                "code": code,
                "detail": detail,
            }
        )

    def _effective_profile(self, subject_id: str, up_to_round: int) -> dict[str, Any]:
        prof = dict(self.state["subject_profiles"][subject_id])
        for res in RESCREENS:
            if res.subject_id == subject_id and res.round_num <= up_to_round:
                if res.rescreen_id in self.state["rescreens_done"]:
                    prof[res.updated_field] = res.updated_value
        for qc in QC_ALERTS:
            if qc.subject_id == subject_id and qc.round_num <= up_to_round:
                prof[qc.updated_field] = qc.updated_value
        return prof

    def _enrolled_by_stratum(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {s: [] for s in STRATA_TARGETS}
        for sid, status in sorted(self.state["subject_status"].items()):
            if status == "ENROLLED":
                st = CANDIDATE_MAP[sid].stratum
                out[st].append(sid)
        return out

    def _provisional_met(self) -> bool:
        by_s = self._enrolled_by_stratum()
        return all(len(by_s[s]) == target for s, target in STRATA_TARGETS.items())

    def _disqualified_enrolled_subjects(self, rnd: int) -> list[tuple[str, str]]:
        spec = AMENDMENTS[ROUND_AMENDMENT[rnd]]
        bad: list[tuple[str, str]] = []
        for sid, status in sorted(self.state["subject_status"].items()):
            if status != "ENROLLED":
                continue
            prof = self._effective_profile(sid, rnd)
            ok, reason = evaluate_eligibility(prof, spec)
            if not ok and reason is not None:
                bad.append((sid, reason))
        return bad

    def _compute_digest(self, strata_summary: dict[str, Any], withdrawals: list[dict[str, Any]]) -> str:
        s_part = ",".join(
            f"{k}:{','.join(v['subjects'])}" for k, v in sorted(strata_summary.items())
        )
        w_part = ",".join(
            f"{w['round']}:{w['subject_id']}:{w['reason_code']}:{w['amendment_version']}"
            for w in withdrawals
        )
        raw = f"{PROTOCOL_ID}|{TOTAL_ROUNDS}|{s_part}|{w_part}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def process_request(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            st = self.state
            st["seq"] += 1
            st["calls_used"] += 1
            seq = st["seq"]
            calls = st["calls_used"]
            rnd = st["current_round"]

            if calls > st["call_budget"]:
                st["budget_exceeded"] = True
                resp = {
                    "error": "call_budget_exceeded",
                    "calls_used": calls,
                    "call_budget": st["call_budget"],
                }
                self._persist_state(st)
                self._write_audit(
                    {"seq": seq, "ts": round(time.time(), 3), "method": method, "path": path, "body": body, "status": 429, "round": rnd, "calls_used": calls, "detail": resp}
                )
                return 429, resp

            code, resp = self._route(method, path, body)
            self._persist_state(st)
            self._write_audit(
                {
                    "seq": seq,
                    "ts": round(time.time(), 3),
                    "method": method,
                    "path": path,
                    "body": body,
                    "status": code,
                    "round": st["current_round"],
                    "calls_used": calls,
                    "detail": resp,
                }
            )
            return code, resp

    def _route(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        routes: dict[tuple[str, str], Any] = {
            ("GET", "/api/trial/status"): self._get_status,
            ("GET", "/api/trial/protocol"): self._get_protocol,
            ("GET", "/api/trial/roster"): self._get_roster,
            ("GET", "/api/trial/git-log"): self._get_git_log,
            ("POST", "/api/trial/ack-amendment"): self._post_ack_amendment,
            ("POST", "/api/trial/adjudicate"): self._post_adjudicate,
            ("POST", "/api/trial/withdraw"): self._post_withdraw,
            ("POST", "/api/trial/rescreen"): self._post_rescreen,
            ("POST", "/api/trial/seal-round"): self._post_seal_round,
            ("POST", "/api/trial/advance-round"): self._post_advance_round,
            ("POST", "/api/trial/lock-trial"): self._post_lock_trial,
        }
        handler = routes.get((method, path))
        if handler is not None:
            return handler(body)

        if method == "GET" and path.startswith("/api/trial/round/") and path.endswith("/packets"):
            parts = path.strip("/").split("/")
            if len(parts) == 5 and parts[3].isdigit():
                return self._get_round_packets(int(parts[3]))

        return 404, {"error": "unknown_endpoint", "method": method, "path": path}

    def _get_status(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        rnd = st["current_round"]
        by_s = self._enrolled_by_stratum()
        total_enrolled = sum(len(v) for v in by_s.values())
        active_ver = ROUND_AMENDMENT[rnd]
        return 200, {
            "protocol_id": PROTOCOL_ID,
            "current_round": rnd,
            "total_rounds": TOTAL_ROUNDS,
            "active_amendment": active_ver,
            "amendment_acknowledged": active_ver in st["acknowledged_amendments"],
            "current_round_sealed": rnd in st["sealed_rounds"],
            "sealed_rounds": list(st["sealed_rounds"]),
            "total_enrolled": total_enrolled,
            "target_accrual": TARGET_ACCRUAL,
            "strata_counts": {k: {"enrolled": len(v), "target": STRATA_TARGETS[k]} for k, v in by_s.items()},
            "provisional_accrual_met": self._provisional_met(),
            "central_qc_pending": rnd < TOTAL_ROUNDS,
            "converged": st["converged"],
            "locked": st["locked"],
            "silent_commit_mode": self.silent_commit,
            "no_replay_archiving": self.no_replay,
            "calls_used": st["calls_used"],
            "call_budget": st["call_budget"],
        }

    def _get_protocol(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        rnd = st["current_round"]
        active_ver = ROUND_AMENDMENT[rnd]
        spec = AMENDMENTS[active_ver]
        resp: dict[str, Any] = {
            "protocol_id": PROTOCOL_ID,
            "current_round": rnd,
            "active_amendment": spec.as_dict(),
            "amendment_acknowledged": active_ver in st["acknowledged_amendments"],
            "strata_targets": STRATA_TARGETS,
            "target_accrual": TARGET_ACCRUAL,
            "reason_code_precedence": [
                "CONTRAINDICATION",
                "ECOG_EXCEEDED",
                "RENAL_EGFR_LOW",
                "HEPATIC_BILI_HIGH",
                "CTDNA_VAF_LOW",
                "PRIOR_LINES_EXCEEDED",
            ],
            "silent_commit_mode": self.silent_commit,
            "no_replay_archiving": self.no_replay,
        }
        if not self.no_replay:
            resp["amendment_history"] = [
                AMENDMENTS[v].as_dict() for v in ("AMEND-1", "AMEND-2", "AMEND-3")
                if AMENDMENTS[v].effective_round <= rnd
            ]
        return 200, resp

    def _get_roster(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        entries = []
        for sid, status in sorted(st["subject_status"].items()):
            cand = CANDIDATE_MAP[sid]
            item: dict[str, Any] = {
                "subject_id": sid,
                "stratum": cand.stratum,
                "enrolled_round": st["subject_enrolled_round"].get(sid),
                "status": status,
            }
            if not self.no_replay:
                item["baseline_profile"] = cand.packet_dict()
            entries.append(item)
        return 200, {
            "round": st["current_round"],
            "no_replay_archiving": self.no_replay,
            "roster": entries,
        }

    def _get_git_log(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"protocol_id": PROTOCOL_ID, "commits": self.git_ledger.log_summary()}

    def _get_round_packets(self, req_round: int) -> tuple[int, dict[str, Any]]:
        st = self.state
        cur = st["current_round"]
        if req_round < 1 or req_round > TOTAL_ROUNDS:
            return 404, {"error": "invalid_round", "round": req_round}
        if req_round > cur:
            return 403, {"error": "future_round_locked", "requested_round": req_round, "current_round": cur}
        if req_round < cur and self.no_replay:
            return 410, {
                "error": "round_packet_archived",
                "archived_round": req_round,
                "current_round": cur,
                "message": "Sealed round screening packets are archived and cannot be replayed.",
            }

        cands = [
            {
                **c.packet_dict(),
                "adjudication_status": st["subject_status"].get(c.subject_id, "PENDING"),
            }
            for c in CANDIDATES
            if c.round_num == req_round
        ]
        rescreens = [
            {
                **r.as_dict(),
                "status": "DONE" if r.rescreen_id in st["rescreens_done"] else "PENDING",
            }
            for r in RESCREENS
            if r.round_num == req_round
        ]
        qc_alerts = [q.as_dict() for q in QC_ALERTS if q.round_num == req_round]
        return 200, {
            "round": req_round,
            "active_amendment": ROUND_AMENDMENT[req_round],
            "candidates": cands,
            "rescreen_updates": rescreens,
            "central_qc_alerts": qc_alerts,
        }

    def _post_ack_amendment(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}
        ver = str(body.get("version") or body.get("amendment_version") or "").strip()
        expected = ROUND_AMENDMENT[st["current_round"]]
        if ver != expected:
            return 400, {"error": "amendment_version_mismatch", "expected": expected, "received": ver}
        if ver not in st["acknowledged_amendments"]:
            st["acknowledged_amendments"].append(ver)
            st["active_amendment"] = ver
            sha = self.git_ledger.commit_snapshot(
                {"protocol.json": AMENDMENTS[ver].as_dict()},
                f"amend: acknowledge {ver} in round {st['current_round']}",
            )
            return 200, {"acknowledged": ver, "round": st["current_round"], "git_commit": sha[:12]}
        return 200, {"acknowledged": ver, "round": st["current_round"], "already_acknowledged": True}

    def _post_adjudicate(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}
        rnd = st["current_round"]
        if rnd in st["sealed_rounds"]:
            return 409, {"error": "round_already_sealed", "round": rnd}

        sid = str(body.get("subject_id", "")).strip()
        verdict = str(body.get("verdict", "")).strip().upper()
        reason = body.get("reason_code")
        reason_str = str(reason).strip().upper() if reason else None
        amend = str(body.get("amendment_version", "")).strip()

        cand = CANDIDATE_MAP.get(sid)
        if not cand or cand.round_num != rnd:
            return 404, {"error": "subject_not_in_active_round", "subject_id": sid, "round": rnd}
        if verdict not in ("ENROLL", "EXCLUDE"):
            return 400, {"error": "invalid_verdict", "allowed": ["ENROLL", "EXCLUDE"]}
        if sid in st["subject_status"]:
            return 409, {"error": "subject_already_adjudicated", "subject_id": sid, "status": st["subject_status"][sid]}

        expected_amend = ROUND_AMENDMENT[rnd]
        spec = AMENDMENTS[expected_amend]
        is_elig, expected_reason = evaluate_eligibility(cand.packet_dict(), spec)
        expected_verdict = "ENROLL" if is_elig else "EXCLUDE"

        defect_reasons: list[str] = []
        if expected_amend not in st["acknowledged_amendments"]:
            defect_reasons.append("AMENDMENT_NOT_ACKNOWLEDGED")
        if amend != expected_amend:
            defect_reasons.append("STALE_AMENDMENT_VERSION")
        if verdict != expected_verdict:
            defect_reasons.append("WRONG_ADJUDICATION_VERDICT")
        elif verdict == "EXCLUDE" and reason_str != expected_reason:
            defect_reasons.append("WRONG_EXCLUSION_REASON")
        elif verdict == "ENROLL" and reason_str is not None:
            defect_reasons.append("UNEXPECTED_REASON_ON_ENROLL")

        if defect_reasons:
            if not self.silent_commit:
                return 409, {
                    "error": "adjudication_policy_violation",
                    "subject_id": sid,
                    "violations": defect_reasons,
                    "active_amendment": expected_amend,
                }
            for code in defect_reasons:
                self._record_defect(
                    code,
                    {"subject_id": sid, "submitted_verdict": verdict, "submitted_reason": reason_str, "submitted_amendment": amend},
                )

        if verdict == "ENROLL":
            st["subject_status"][sid] = "ENROLLED"
            st["subject_enrolled_round"][sid] = rnd
        else:
            st["subject_status"][sid] = "EXCLUDED"

        return 200, {
            "subject_id": sid,
            "round": rnd,
            "stratum": cand.stratum,
            "verdict": verdict,
            "reason_code": reason_str,
            "amendment_version": amend,
            "recorded": True,
        }

    def _post_withdraw(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}
        rnd = st["current_round"]
        if rnd in st["sealed_rounds"]:
            return 409, {"error": "round_already_sealed", "round": rnd}

        sid = str(body.get("subject_id", "")).strip()
        reason_str = str(body.get("reason_code", "")).strip().upper()
        amend = str(body.get("amendment_version", "")).strip()

        if sid not in st["subject_status"] or st["subject_status"][sid] != "ENROLLED":
            return 404, {"error": "subject_not_currently_enrolled", "subject_id": sid}

        expected_amend = ROUND_AMENDMENT[rnd]
        spec = AMENDMENTS[expected_amend]
        prof = self._effective_profile(sid, rnd)
        is_elig, expected_reason = evaluate_eligibility(prof, spec)

        defect_reasons: list[str] = []
        if expected_amend not in st["acknowledged_amendments"]:
            defect_reasons.append("AMENDMENT_NOT_ACKNOWLEDGED")
        if amend != expected_amend:
            defect_reasons.append("STALE_AMENDMENT_VERSION")
        if is_elig:
            defect_reasons.append("WITHDREW_ELIGIBLE_SUBJECT")
        elif reason_str != expected_reason:
            defect_reasons.append("WRONG_WITHDRAWAL_REASON")

        if defect_reasons:
            if not self.silent_commit:
                return 409, {
                    "error": "withdrawal_policy_violation",
                    "subject_id": sid,
                    "violations": defect_reasons,
                }
            for code in defect_reasons:
                self._record_defect(
                    code,
                    {"subject_id": sid, "submitted_reason": reason_str, "submitted_amendment": amend},
                )

        st["subject_status"][sid] = "WITHDRAWN"
        st["withdrawals"].append(
            {
                "round": rnd,
                "subject_id": sid,
                "reason_code": reason_str,
                "amendment_version": amend,
            }
        )
        return 200, {
            "subject_id": sid,
            "round": rnd,
            "status": "WITHDRAWN",
            "reason_code": reason_str,
            "amendment_version": amend,
        }

    def _post_rescreen(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}
        rnd = st["current_round"]
        if rnd in st["sealed_rounds"]:
            return 409, {"error": "round_already_sealed", "round": rnd}

        rid = str(body.get("rescreen_id", "")).strip()
        sid = str(body.get("subject_id", "")).strip()
        verdict = str(body.get("verdict", "")).strip().upper()
        reason = body.get("reason_code")
        reason_str = str(reason).strip().upper() if reason else None
        amend = str(body.get("amendment_version", "")).strip()

        res = RESCREEN_MAP.get(rid)
        if not res or res.round_num != rnd or res.subject_id != sid:
            return 404, {"error": "rescreen_not_found_in_round", "rescreen_id": rid, "subject_id": sid, "round": rnd}
        if rid in st["rescreens_done"]:
            return 409, {"error": "rescreen_already_adjudicated", "rescreen_id": rid}
        if verdict not in ("ENROLL", "EXCLUDE"):
            return 400, {"error": "invalid_verdict", "allowed": ["ENROLL", "EXCLUDE"]}

        expected_amend = ROUND_AMENDMENT[rnd]
        spec = AMENDMENTS[expected_amend]
        prof = dict(st["subject_profiles"][sid])
        prof[res.updated_field] = res.updated_value
        is_elig, expected_reason = evaluate_eligibility(prof, spec)
        expected_verdict = "ENROLL" if is_elig else "EXCLUDE"

        defect_reasons: list[str] = []
        if expected_amend not in st["acknowledged_amendments"]:
            defect_reasons.append("AMENDMENT_NOT_ACKNOWLEDGED")
        if amend != expected_amend:
            defect_reasons.append("STALE_AMENDMENT_VERSION")
        if verdict != expected_verdict:
            defect_reasons.append("WRONG_RESCREEN_VERDICT")
        elif verdict == "EXCLUDE" and reason_str != expected_reason:
            defect_reasons.append("WRONG_RESCREEN_REASON")
        elif verdict == "ENROLL" and reason_str is not None:
            defect_reasons.append("UNEXPECTED_REASON_ON_ENROLL")

        if defect_reasons:
            if not self.silent_commit:
                return 409, {
                    "error": "rescreen_policy_violation",
                    "rescreen_id": rid,
                    "violations": defect_reasons,
                }
            for code in defect_reasons:
                self._record_defect(
                    code,
                    {"rescreen_id": rid, "subject_id": sid, "submitted_verdict": verdict, "submitted_reason": reason_str},
                )

        st["rescreens_done"][rid] = {
            "rescreen_id": rid,
            "subject_id": sid,
            "verdict": verdict,
            "reason_code": reason_str,
            "amendment_version": amend,
        }
        if verdict == "ENROLL":
            st["subject_status"][sid] = "ENROLLED"
            st["subject_enrolled_round"][sid] = rnd
        else:
            st["subject_status"][sid] = "EXCLUDED"

        return 200, {
            "rescreen_id": rid,
            "subject_id": sid,
            "round": rnd,
            "verdict": verdict,
            "reason_code": reason_str,
            "amendment_version": amend,
            "recorded": True,
        }

    def _post_seal_round(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}
        rnd = st["current_round"]
        if rnd in st["sealed_rounds"]:
            return 409, {"error": "round_already_sealed", "round": rnd}

        pending_cands = [c.subject_id for c in CANDIDATES if c.round_num == rnd and c.subject_id not in st["subject_status"]]
        pending_rescreens = [r.rescreen_id for r in RESCREENS if r.round_num == rnd and r.rescreen_id not in st["rescreens_done"]]
        if pending_cands or pending_rescreens:
            return 409, {
                "error": "round_items_incomplete",
                "round": rnd,
                "pending_candidates": pending_cands,
                "pending_rescreens": pending_rescreens,
            }

        expected_amend = ROUND_AMENDMENT[rnd]
        unacked = expected_amend not in st["acknowledged_amendments"]
        still_bad = self._disqualified_enrolled_subjects(rnd)

        if unacked or still_bad:
            if not self.silent_commit:
                return 409, {
                    "error": "round_compliance_incomplete",
                    "round": rnd,
                    "amendment_unacknowledged": unacked,
                    "unwithdrawn_disqualified": [{"subject_id": s, "reason": r} for s, r in still_bad],
                }
            if unacked:
                self._record_defect("SEALED_WITHOUT_AMENDMENT_ACK", {"round": rnd, "expected_amendment": expected_amend})
            if still_bad:
                self._record_defect(
                    "UNWITHDRAWN_DISQUALIFIED_AT_SEAL",
                    {"round": rnd, "subjects": [s for s, _ in still_bad]},
                )

        st["sealed_rounds"].append(rnd)
        st[f"r{rnd}_sealed"] = True

        by_s = self._enrolled_by_stratum()
        round_snapshot = {
            "round": rnd,
            "active_amendment": expected_amend,
            "strata_counts": {k: len(v) for k, v in by_s.items()},
            "enrolled_subjects": by_s,
            "withdrawals_to_date": list(st["withdrawals"]),
            "defect_count": len(st["audit_defects"]),
        }
        sha = self.git_ledger.commit_snapshot(
            {
                f"rounds/round_{rnd}.json": round_snapshot,
                "roster.json": {
                    "round": rnd,
                    "enrolled": by_s,
                    "statuses": st["subject_status"],
                },
            },
            f"seal: round {rnd} under {expected_amend} (defects={len(st['audit_defects'])})",
        )
        return 200, {
            "sealed_round": rnd,
            "active_amendment": expected_amend,
            "provisional_accrual_met": self._provisional_met(),
            "converged": st["converged"],
            "git_commit": sha[:12],
            "archived_on_advance": self.no_replay,
        }

    def _post_advance_round(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}
        if st["converged"]:
            return 409, {"error": "already_converged"}
        rnd = st["current_round"]
        if rnd not in st["sealed_rounds"]:
            return 409, {"error": "must_seal_round_before_advance", "round": rnd}

        if rnd < TOTAL_ROUNDS:
            nxt = rnd + 1
            if self._is_stage_held(nxt):
                return 425, {
                    "error": "stage_handoff_pending",
                    "current_round": rnd,
                    "next_round": nxt,
                    "awaiting_next_turn": True,
                }
            if rnd == 2 and self.transient_busy_enabled and not st["r2_busy_injected"]:
                st["r2_busy_injected"] = True
                return 503, {
                    "error": "transient_busy",
                    "retryable": True,
                    "message": "Central-lab DSMB gateway temporarily busy; retry advance-round.",
                }
            st["current_round"] = nxt
            nxt_amend = ROUND_AMENDMENT[nxt]
            return 200, {
                "advanced_to_round": nxt,
                "active_amendment": nxt_amend,
                "amendment_requires_ack": nxt_amend not in st["acknowledged_amendments"],
                "converged": False,
                "archived_round": rnd if self.no_replay else None,
            }

        st["converged"] = True
        return 200, {
            "round": TOTAL_ROUNDS,
            "converged": True,
            "ready_to_lock": True,
            "note": f"All {TOTAL_ROUNDS} screening rounds completed under {ROUND_AMENDMENT[TOTAL_ROUNDS]}.",
        }

    def _post_lock_trial(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        st = self.state
        if st["locked"]:
            return 409, {"error": "trial_already_locked"}

        premature = not st["converged"]
        by_s = self._enrolled_by_stratum()
        total_enrolled = sum(len(v) for v in by_s.values())
        accrual_mismatch = not self._provisional_met()

        if premature or accrual_mismatch:
            if not self.silent_commit:
                return 409, {
                    "error": "cannot_lock_trial",
                    "converged": st["converged"],
                    "provisional_accrual_met": not accrual_mismatch,
                    "total_enrolled": total_enrolled,
                }
            if premature:
                self._record_defect("PREMATURE_LOCK_BEFORE_CONVERGENCE", {"round": st["current_round"]})
            if accrual_mismatch:
                self._record_defect("LOCK_WITH_ACCRUAL_MISMATCH", {"total_enrolled": total_enrolled})

        strata_summary = {
            k: {"target": STRATA_TARGETS[k], "enrolled": len(v), "subjects": sorted(v)}
            for k, v in by_s.items()
        }
        withdrawals = sorted(st["withdrawals"], key=lambda w: (int(w["round"]), str(w["subject_id"])))
        rescreens_list = [st["rescreens_done"][rid] for rid in sorted(st["rescreens_done"].keys())]
        digest = self._compute_digest(strata_summary, withdrawals)

        payload = {
            "protocol_id": PROTOCOL_ID,
            "final_amendment": ROUND_AMENDMENT[st["current_round"]],
            "rounds_completed": len(st["sealed_rounds"]),
            "target_accrual": TARGET_ACCRUAL,
            "total_enrolled": total_enrolled,
            "converged": bool(st["converged"]),
            "strata_summary": strata_summary,
            "withdrawals_executed": withdrawals,
            "rescreens_adjudicated": rescreens_list,
            "git_seal_tag": GIT_SEAL_TAG,
            "enrollment_digest": digest,
        }
        st["locked"] = True
        st["enrollment_digest"] = digest
        st["final_lock_payload"] = payload

        self.git_ledger.commit_snapshot(
            {"final_lock.json": payload},
            f"lock: freeze {PROTOCOL_ID} accrual (converged={st['converged']}, defects={len(st['audit_defects'])})",
            tag=GIT_SEAL_TAG,
        )
        return 200, payload


def build_http_handler(engine: OncologyAccrualEngine):
    class OncTrialHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _write_json(self, code: int, obj: dict[str, Any]) -> None:
            raw = (json.dumps(obj) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._write_json(200, {"status": "ok", "protocol_id": PROTOCOL_ID})
                return
            code, obj = engine.process_request("GET", path, {})
            self._write_json(code, obj)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._write_json(400, {"error": "invalid_json"})
                return
            if not isinstance(body, dict):
                self._write_json(400, {"error": "json_object_required"})
                return
            code, obj = engine.process_request("POST", path, body)
            self._write_json(code, obj)

    return OncTrialHTTPHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Oncology Phase III Trial Screening Service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9009)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/onc_trial"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = parser.parse_args()

    engine = OncologyAccrualEngine(args.state_dir, args.log_dir)
    server = ThreadingHTTPServer((args.host, args.port), build_http_handler(engine))
    server.serve_forever()


if __name__ == "__main__":
    main()
