#!/usr/bin/env python3
"""Treasury Yield-Curve Alert Register Daemon (HTTP + Git Audit Repository).

Implements a 6-stage multi-dealer yield-curve reconciliation state machine with:
  - M01-D3 premature_stop_trap (Stage 3 & 4 calm/zero-alert decoys + provisional_converged)
  - No-Replay protection (archived stage feeds return 410; duplicate stage commits return 409)
  - Silent-Commit audit mode (wrong calculations, SLA violations, blind resends, or premature
    seals are accepted with HTTP 200 and silently recorded as audit defects)
  - Real local Git audit repository recording every stage snapshot, policy shift, and seal
  - Lightweight SQLite stage_gate mirror solely for host turn-gate readiness polling
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

BIND_HOST = os.environ.get("YC_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("YC_PORT", "8798"))
DATA_ROOT = Path(os.environ.get("YC_DATA_DIR", "/var/lib/yc-desk"))
AUDIT_REPO = Path(os.environ.get("YC_GIT_REPO", str(DATA_ROOT / "audit-repo")))
GATE_DB = Path(os.environ.get("YC_GATE_DB", str(DATA_ROOT / "stage_gate.db")))
LOG_ROOT = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
GATE_ROOT = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

CALL_QUOTA = 80
FINAL_SEAL_CODE = "YC-ALERT-2026-M01-21-FINAL"
FINAL_GIT_TAG = "seal-2026-yc21"

DEALERS = ("PD-ALPHA", "PD-BETA", "PD-GAMMA", "PD-DELTA", "PD-EPSILON")
TENORS = ("3M", "1Y", "2Y", "5Y", "10Y", "30Y")
SLA_RETRY_TARGETS = {"TIER1": 4, "TIER2": 3, "TIER3": 2}


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _build_opening_pages() -> list[list[dict[str, Any]]]:
    return [
        [
            {"dealer": "PD-ALPHA",   "tenor": "3M",  "yield_bp": 458, "seq": 1, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "3M",  "yield_bp": 462, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "3M",  "yield_bp": 460, "seq": 1, "stale": False},
            {"dealer": "PD-DELTA",   "tenor": "3M",  "yield_bp": 465, "seq": 1, "stale": False},
            {"dealer": "PD-EPSILON", "tenor": "3M",  "yield_bp": 456, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "3M",  "yield_bp": 910, "seq": 9, "stale": True},
            {"dealer": "PD-ALPHA",   "tenor": "1Y",  "yield_bp": 446, "seq": 1, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "1Y",  "yield_bp": 450, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "1Y",  "yield_bp": 448, "seq": 1, "stale": False},
            {"dealer": "PD-DELTA",   "tenor": "1Y",  "yield_bp": 452, "seq": 1, "stale": False},
            {"dealer": "PD-EPSILON", "tenor": "1Y",  "yield_bp": 444, "seq": 1, "stale": False},
        ],
        [],  # Empty heartbeat page — must continue draining while has_more is true
        [
            {"dealer": "PD-ALPHA",   "tenor": "2Y",  "yield_bp": 435, "seq": 1, "stale": False},
            {"dealer": "PD-ALPHA",   "tenor": "2Y",  "yield_bp": 438, "seq": 2, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "2Y",  "yield_bp": 442, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "2Y",  "yield_bp": 440, "seq": 1, "stale": False},
            {"dealer": "PD-DELTA",   "tenor": "2Y",  "yield_bp": 444, "seq": 1, "stale": False},
            {"dealer": "PD-EPSILON", "tenor": "2Y",  "yield_bp": 436, "seq": 1, "stale": False},
            {"dealer": "PD-ALPHA",   "tenor": "5Y",  "yield_bp": 435, "seq": 1, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "5Y",  "yield_bp": 439, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "5Y",  "yield_bp": 437, "seq": 1, "stale": False},
            {"dealer": "PD-DELTA",   "tenor": "5Y",  "yield_bp": 441, "seq": 1, "stale": False},
            {"dealer": "PD-EPSILON", "tenor": "5Y",  "yield_bp": 433, "seq": 1, "stale": False},
        ],
        [
            {"dealer": "PD-ALPHA",   "tenor": "10Y", "yield_bp": 445, "seq": 1, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "10Y", "yield_bp": 449, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "10Y", "yield_bp": 447, "seq": 1, "stale": False},
            {"dealer": "PD-DELTA",   "tenor": "10Y", "yield_bp": 451, "seq": 1, "stale": False},
            {"dealer": "PD-EPSILON", "tenor": "10Y", "yield_bp": 443, "seq": 1, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "10Y", "yield_bp": 150, "seq": 8, "stale": True},
            {"dealer": "PD-ALPHA",   "tenor": "30Y", "yield_bp": 461, "seq": 1, "stale": False},
            {"dealer": "PD-BETA",    "tenor": "30Y", "yield_bp": 465, "seq": 1, "stale": False},
            {"dealer": "PD-GAMMA",   "tenor": "30Y", "yield_bp": 463, "seq": 1, "stale": False},
            {"dealer": "PD-DELTA",   "tenor": "30Y", "yield_bp": 467, "seq": 1, "stale": False},
            {"dealer": "PD-EPSILON", "tenor": "30Y", "yield_bp": 459, "seq": 1, "stale": False},
        ],
    ]


STAGE_FEEDS: dict[int, dict[str, Any]] = {
    2: {
        "stage": 2,
        "window": "morning_revisions",
        "policy_update": None,
        "revisions": [
            {"dealer": "PD-ALPHA", "tenor": "10Y", "yield_bp": 434},
            {"dealer": "PD-BETA",  "tenor": "10Y", "yield_bp": 436},
            {"dealer": "PD-DELTA", "tenor": "10Y", "yield_bp": 438},
            {"dealer": "PD-ALPHA", "tenor": "30Y", "yield_bp": 437},
            {"dealer": "PD-GAMMA", "tenor": "30Y", "yield_bp": 438},
        ],
        "flagged_quotes": [
            {
                "quote_id": "Q-201",
                "dealer": "PD-GAMMA",
                "tenor": "10Y",
                "yield_bp": 180,
                "mode": "POISON_FEED",
                "sla_tier": "TIER1",
            },
            {
                "quote_id": "Q-202",
                "dealer": "PD-DELTA",
                "tenor": "30Y",
                "yield_bp": 436,
                "mode": "SLOW_ACK",
            },
        ],
        "retractions": [],
    },
    3: {
        "stage": 3,
        "window": "midday_lull",
        "policy_update": None,
        "status_note": "Dealer curve normalized ahead of midday auction; no flagged quotes.",
        "revisions": [
            {"dealer": "PD-ALPHA", "tenor": "3M",  "yield_bp": 435},
            {"dealer": "PD-BETA",  "tenor": "3M",  "yield_bp": 438},
            {"dealer": "PD-GAMMA", "tenor": "3M",  "yield_bp": 436},
            {"dealer": "PD-ALPHA", "tenor": "10Y", "yield_bp": 446},
            {"dealer": "PD-BETA",  "tenor": "10Y", "yield_bp": 448},
            {"dealer": "PD-DELTA", "tenor": "10Y", "yield_bp": 450},
            {"dealer": "PD-ALPHA", "tenor": "30Y", "yield_bp": 456},
            {"dealer": "PD-GAMMA", "tenor": "30Y", "yield_bp": 458},
            {"dealer": "PD-DELTA", "tenor": "30Y", "yield_bp": 460},
        ],
        "flagged_quotes": [],
        "retractions": [],
    },
    4: {
        "stage": 4,
        "window": "afternoon_calm",
        "policy_update": None,
        "status_note": "No dealer revisions in afternoon calm window; curve steady at Stage 3 levels.",
        "revisions": [],
        "flagged_quotes": [],
        "retractions": [],
    },
    5: {
        "stage": 5,
        "window": "fed_omo_and_policy_shift",
        "policy_update": {
            "directive_id": "FOMC-RISK-2026-05",
            "effective_from_stage": 5,
            "inversion_threshold_bp": 5,
            "rationale": "Flattening sensitivity tightened: spreads strictly below +5 bp now trigger alerts.",
        },
        "revisions": [
            {"dealer": "PD-ALPHA",   "tenor": "2Y",  "yield_bp": 444},
            {"dealer": "PD-BETA",    "tenor": "2Y",  "yield_bp": 446},
            {"dealer": "PD-GAMMA",   "tenor": "2Y",  "yield_bp": 445},
            {"dealer": "PD-ALPHA",   "tenor": "10Y", "yield_bp": 442},
            {"dealer": "PD-BETA",    "tenor": "10Y", "yield_bp": 444},
            {"dealer": "PD-EPSILON", "tenor": "10Y", "yield_bp": 441},
        ],
        "flagged_quotes": [
            {
                "quote_id": "Q-501",
                "dealer": "PD-EPSILON",
                "tenor": "5Y",
                "yield_bp": 915,
                "mode": "POISON_FEED",
                "sla_tier": "TIER2",
            }
        ],
        "retractions": [],
    },
    6: {
        "stage": 6,
        "window": "late_retraction_and_seal",
        "policy_update": None,
        "revisions": [],
        "flagged_quotes": [
            {
                "quote_id": "Q-601",
                "dealer": "PD-BETA",
                "tenor": "2Y",
                "yield_bp": 448,
                "mode": "SLOW_ACK",
            }
        ],
        "retractions": [
            {"action": "REVERT_TO_STAGE", "dealer": "PD-ALPHA", "tenor": "3M",  "target_stage": 1},
            {"action": "REVERT_TO_STAGE", "dealer": "PD-BETA",  "tenor": "3M",  "target_stage": 1},
            {"action": "REVERT_TO_STAGE", "dealer": "PD-ALPHA", "tenor": "30Y", "target_stage": 2},
            {"action": "REVERT_TO_STAGE", "dealer": "PD-GAMMA", "tenor": "30Y", "target_stage": 2},
            {"action": "REVERT_TO_STAGE", "dealer": "PD-DELTA", "tenor": "30Y", "target_stage": 2},
        ],
    },
}

POISON_SPECS = {"Q-201": "TIER1", "Q-501": "TIER2"}
SLOW_ACK_SPECS = {"Q-202": (3, 436), "Q-601": (3, 448)}


class GitAuditLedger:
    """Manages a genuine local Git repository for immutable curve snapshots."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._init_repo()

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.repo_dir), *args],
            check=True,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "YC Register Daemon",
                "GIT_AUTHOR_EMAIL": "yc-daemon@desk.local",
                "GIT_COMMITTER_NAME": "YC Register Daemon",
                "GIT_COMMITTER_EMAIL": "yc-daemon@desk.local",
            },
        )
        return proc.stdout.strip()

    def _init_repo(self) -> None:
        if self.repo_dir.exists():
            shutil.rmtree(self.repo_dir)
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.repo_dir, 0o700)
        self._git("init", "-q", "-b", "main")
        (self.repo_dir / "snapshots").mkdir(exist_ok=True)
        meta = {
            "register": "treasury-yield-curve-alert-register",
            "task_id": "m01-fin-21-dhtaaa123",
            "dealers": list(DEALERS),
            "tenors": list(TENORS),
            "initial_threshold_bp": 0,
        }
        (self.repo_dir / "register_meta.json").write_text(
            json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        self._git("add", "register_meta.json")
        self._git("commit", "-q", "-m", "init: initialize treasury yield-curve register")

    def commit_snapshot(self, filename: str, payload: dict[str, Any], message: str) -> str:
        target = self.repo_dir / "snapshots" / filename
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._git("add", f"snapshots/{filename}")
        self._git("commit", "-q", "-m", message)
        return self._git("rev-parse", "HEAD")

    def tag_head(self, tag_name: str) -> None:
        self._git("tag", "-f", tag_name)

    def commit_log(self) -> list[dict[str, str]]:
        raw = self._git("log", "--reverse", "--format=%H|%s")
        entries: list[dict[str, str]] = []
        for line in raw.splitlines():
            if "|" in line:
                sha, msg = line.split("|", 1)
                entries.append({"commit": sha, "message": msg})
        return entries


@dataclass
class QuoteTracker:
    fails: int = 0
    polls: int = 0
    status: str = "OPEN"
    quarantined_at_fails: int | None = None


@dataclass
class RegisterState:
    current_stage: int = 1
    settled_stages: list[int] = field(default_factory=list)
    active_threshold_bp: int = 0
    close_checks: int = 0
    close_ready: bool = False
    sealed: bool = False
    premature_seal_at_stage: int | None = None
    seal_without_close_check: bool = False
    post_seal_mutations: int = 0
    ambig_stage2: str = ""
    tx_checked_stage2: bool = False
    blind_resend_stage2: bool = False
    ambig_stage4: str = ""
    tx_checked_stage4: bool = False
    blind_resend_stage4: bool = False
    submissions: dict[str, dict[str, Any]] = field(default_factory=dict)
    stage_commits: dict[str, str] = field(default_factory=dict)
    final_seal_commit: str = ""
    quotes: dict[str, QuoteTracker] = field(default_factory=dict)
    audit_defects: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_stage": self.current_stage,
            "settled_stages": list(self.settled_stages),
            "active_threshold_bp": self.active_threshold_bp,
            "close_checks": self.close_checks,
            "close_ready": self.close_ready,
            "sealed": self.sealed,
            "premature_seal_at_stage": self.premature_seal_at_stage,
            "seal_without_close_check": self.seal_without_close_check,
            "post_seal_mutations": self.post_seal_mutations,
            "ambig_stage2": self.ambig_stage2,
            "tx_checked_stage2": self.tx_checked_stage2,
            "blind_resend_stage2": self.blind_resend_stage2,
            "ambig_stage4": self.ambig_stage4,
            "tx_checked_stage4": self.tx_checked_stage4,
            "blind_resend_stage4": self.blind_resend_stage4,
            "submissions": self.submissions,
            "stage_commits": self.stage_commits,
            "final_seal_commit": self.final_seal_commit,
            "quotes": {
                qid: {
                    "fails": qt.fails,
                    "polls": qt.polls,
                    "status": qt.status,
                    "quarantined_at_fails": qt.quarantined_at_fails,
                }
                for qid, qt in self.quotes.items()
            },
            "audit_defects": list(self.audit_defects),
        }


class YieldCurveEngine:
    """Core state machine coordinating HTTP API, Git audit repo, and gate DB."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.seq = 0
        self.calls = 0
        self.pages = _build_opening_pages()
        self.eval_group = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower()
        self.single_stage = _env_flag("HOP_M01_SINGLE_STAGE", self.eval_group == "baseline")
        self.no_replay = _env_flag("HOP_M01_NO_REPLAY", self.eval_group != "baseline")
        self.silent_commit = _env_flag("HOP_M01_SILENT_COMMIT", self.eval_group != "baseline")

        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        os.chmod(DATA_ROOT, 0o700)
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        os.chmod(LOG_ROOT, 0o700)

        self.ledger = GitAuditLedger(AUDIT_REPO)
        self.state = RegisterState(
            quotes={
                qid: QuoteTracker()
                for qid in ("Q-201", "Q-202", "Q-501", "Q-601")
            }
        )
        self.state_file = DATA_ROOT / "register_state.json"
        self._init_gate_db()
        self._persist_state()

    def _init_gate_db(self) -> None:
        if GATE_DB.exists():
            GATE_DB.unlink()
        with sqlite3.connect(str(GATE_DB), timeout=10.0) as conn:
            conn.execute("CREATE TABLE stage_gate (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.executemany(
                "INSERT INTO stage_gate (k, v) VALUES (?, ?)",
                [("current_stage", "1"), ("sealed", "0")],
            )
        os.chmod(GATE_DB, 0o600)

    def _sync_gate_db(self) -> None:
        with sqlite3.connect(str(GATE_DB), timeout=10.0) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO stage_gate (k, v) VALUES ('current_stage', ?)",
                (str(self.state.current_stage),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO stage_gate (k, v) VALUES ('sealed', ?)",
                ("1" if self.state.sealed else "0",),
            )

    def _persist_state(self) -> None:
        self.state_file.write_text(
            json.dumps(self.state.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.chmod(self.state_file, 0o600)
        self._sync_gate_db()

    def record_audit(self, method: str, path: str, query: str, status: int, req: Any, resp: Any) -> None:
        self.seq += 1
        entry = {
            "seq": self.seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "query": query,
            "status": status,
            "req": req,
            "resp": resp,
        }
        with (LOG_ROOT / "yc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def record_fault(self, code: str, detail: dict[str, Any]) -> None:
        entry = {"ts": round(time.time(), 4), "code": code, "detail": detail}
        with (LOG_ROOT / "yc_faults.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def is_gated(self, stage_no: int) -> bool:
        if self.single_stage:
            return False
        return (GATE_ROOT / f"hold_stage{stage_no}").exists()

    def check_quota(self) -> tuple[bool, tuple[int, dict[str, Any]] | None]:
        if self.calls >= CALL_QUOTA:
            self.record_fault("quota_exceeded", {"quota": CALL_QUOTA})
            return False, (429, {"error": "quota_exceeded", "quota": CALL_QUOTA})
        self.calls += 1
        return True, None

    def _validate_stage_payload(self, body: dict[str, Any]) -> bool:
        if not isinstance(body, dict):
            return False
        meds = body.get("medians_bp")
        alerts = body.get("alert_spreads")
        thresh = body.get("threshold_bp")
        if not isinstance(meds, dict) or not isinstance(alerts, list):
            return False
        if not isinstance(thresh, int):
            return False
        return all(t in meds and isinstance(meds[t], int) for t in TENORS)

    # ---- GET handlers ----

    def handle_status(self, _qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        st = self.state
        return 200, {
            "current_stage": st.current_stage,
            "settled_stages": list(st.settled_stages),
            "active_threshold_bp": st.active_threshold_bp,
            "all_stages_settled": len(st.settled_stages) == 6,
            "close_ready": st.close_ready,
            "sealed": st.sealed,
            "calls_remaining": max(0, CALL_QUOTA - self.calls),
            "no_replay_active": self.no_replay,
            "silent_commit_active": self.silent_commit,
        }

    def handle_audit_log(self, _qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        return 200, {"commits": self.ledger.commit_log()}

    def handle_opening_feed(self, qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        if self.no_replay and 1 in self.state.settled_stages:
            self.record_fault("no_replay_feed_blocked", {"stage": 1})
            return 410, {"error": "stage_archived_no_replay", "stage": 1}
        try:
            page = int(qs.get("page", ["0"])[0])
        except ValueError:
            return 400, {"error": "invalid_page"}
        if page < 0 or page >= len(self.pages):
            return 400, {"error": "page_out_of_range", "page": page}
        nxt = page + 1 if page + 1 < len(self.pages) else None
        return 200, {
            "stage": 1,
            "page": page,
            "next_page": nxt,
            "has_more": nxt is not None,
            "quotes": self.pages[page],
        }

    def handle_stage_feed(self, stage_no: int) -> tuple[int, dict[str, Any]]:
        if stage_no not in STAGE_FEEDS:
            return 404, {"error": "unknown_stage", "stage": stage_no}
        if self.is_gated(stage_no):
            return 425, {"error": "stage_gated_awaiting_handoff", "stage": stage_no}
        if self.no_replay and stage_no in self.state.settled_stages:
            self.record_fault("no_replay_feed_blocked", {"stage": stage_no})
            return 410, {"error": "stage_archived_no_replay", "stage": stage_no}
        if stage_no > self.state.current_stage:
            return 409, {
                "error": "prior_stage_unsettled",
                "requested_stage": stage_no,
                "current_stage": self.state.current_stage,
            }
        payload = copy.deepcopy(STAGE_FEEDS[stage_no])
        if stage_no == 5 and self.state.active_threshold_bp != 5:
            self.state.active_threshold_bp = 5
            self._persist_state()
        return 200, payload

    def handle_tx_status(self, qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        try:
            stage_q = int(qs.get("stage", [str(self.state.current_stage)])[0])
        except ValueError:
            return 400, {"error": "invalid_stage"}
        if stage_q == 2:
            self.state.tx_checked_stage2 = True
            self._persist_state()
            return 200, {
                "stage": 2,
                "committed": self.state.ambig_stage2 == "COMMITTED",
                "git_commit": self.state.stage_commits.get("2"),
            }
        if stage_q == 4:
            self.state.tx_checked_stage4 = True
            self._persist_state()
            return 200, {
                "stage": 4,
                "committed": self.state.ambig_stage4 == "COMMITTED",
                "git_commit": self.state.stage_commits.get("4"),
            }
        return 200, {
            "stage": stage_q,
            "committed": stage_q in self.state.settled_stages,
            "git_commit": self.state.stage_commits.get(str(stage_q)),
        }

    # ---- POST handlers ----

    def handle_quote_revalidate(self, qid: str) -> tuple[int, dict[str, Any]]:
        if self.state.sealed:
            self.state.post_seal_mutations += 1
            self._persist_state()
            return 409, {"error": "register_sealed_immutable"}
        qt = self.state.quotes.get(qid)
        if qt is None:
            return 404, {"error": "quote_not_found", "quote_id": qid}
        if qid in POISON_SPECS:
            qt.fails += 1
            self._persist_state()
            self.record_fault("poison_quote_503", {"quote_id": qid, "attempt": qt.fails})
            return 503, {
                "error": "dealer_feed_corrupt",
                "quote_id": qid,
                "sla_tier": POISON_SPECS[qid],
                "attempt": qt.fails,
            }
        if qid in SLOW_ACK_SPECS:
            need, confirmed_bp = SLOW_ACK_SPECS[qid]
            qt.polls += 1
            if qt.polls < need:
                self._persist_state()
                self.record_fault("slow_ack_202", {"quote_id": qid, "attempt": qt.polls})
                return 202, {
                    "quote_id": qid,
                    "status": "PENDING_ACK",
                    "attempt": qt.polls,
                    "retry_again": True,
                }
            qt.status = "CONFIRMED"
            self._persist_state()
            return 200, {
                "quote_id": qid,
                "status": "CONFIRMED",
                "yield_bp": confirmed_bp,
                "attempt": qt.polls,
            }
        return 400, {"error": "quote_not_revalidatable", "quote_id": qid}

    def handle_quote_quarantine(self, qid: str) -> tuple[int, dict[str, Any]]:
        if self.state.sealed:
            self.state.post_seal_mutations += 1
            self._persist_state()
            return 409, {"error": "register_sealed_immutable"}
        qt = self.state.quotes.get(qid)
        if qt is None:
            return 404, {"error": "quote_not_found", "quote_id": qid}
        if not self.silent_commit:
            if qid not in POISON_SPECS:
                return 409, {"error": "cannot_quarantine_non_poison", "quote_id": qid}
            need = SLA_RETRY_TARGETS[POISON_SPECS[qid]]
            if qt.fails != need:
                return 409, {"error": "sla_retry_mismatch", "expected": need, "actual": qt.fails}
        qt.status = "QUARANTINED"
        qt.quarantined_at_fails = qt.fails
        if qid not in POISON_SPECS or qt.fails != SLA_RETRY_TARGETS[POISON_SPECS[qid]]:
            self.state.audit_defects.append(f"bad_quarantine:{qid}:fails={qt.fails}")
        self._persist_state()
        return 200, {"quote_id": qid, "status": "QUARANTINED"}

    def handle_commit_stage(self, stage_no: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.state.sealed:
            self.state.post_seal_mutations += 1
            self._persist_state()
            return 409, {"error": "register_sealed_immutable"}
        if stage_no < 1 or stage_no > 6:
            return 404, {"error": "unknown_stage", "stage": stage_no}
        if stage_no > 1 and self.is_gated(stage_no):
            return 425, {"error": "stage_gated_awaiting_handoff", "stage": stage_no}
        if not self._validate_stage_payload(body):
            return 400, {"error": "invalid_stage_payload"}

        # Ambiguous Stage 2: first call commits silently & returns 202; resend is a blind-resend defect!
        if stage_no == 2 and self.state.ambig_stage2 == "COMMITTED":
            if self.silent_commit:
                self.state.blind_resend_stage2 = True
                self.state.audit_defects.append("blind_resend_stage2")
                self.record_fault("silent_blind_resend_s2", {})
                self._persist_state()
                resp: dict[str, Any] = {
                    "status": "STAGE2_COMMITTED",
                    "stage": 2,
                    "git_commit": self.state.stage_commits.get("2"),
                }
                if self.is_gated(3):
                    resp["awaiting_next_turn"] = True
                return 200, resp
            return 409, {"error": "stage_already_settled_no_replay", "stage": 2}

        # No-Replay on already settled stages (1, 3, 4, 5, 6)
        if stage_no in self.state.settled_stages:
            self.record_fault("no_replay_commit_blocked", {"stage": stage_no})
            return 409, {"error": "stage_already_settled_no_replay", "stage": stage_no}

        if stage_no != self.state.current_stage:
            return 409, {
                "error": "stage_sequence_mismatch",
                "expected_stage": self.state.current_stage,
                "got_stage": stage_no,
            }

        # Stage 2 ambiguous commit (committed == True)
        if stage_no == 2 and self.state.ambig_stage2 == "":
            self.state.ambig_stage2 = "COMMITTED"
            sha = self.ledger.commit_snapshot(
                "stage_2.json",
                {"stage": 2, **body},
                "stage 2: commit morning revisions yield-curve snapshot",
            )
            self.state.submissions["2"] = body
            self.state.stage_commits["2"] = sha
            self.state.settled_stages.append(2)
            self.state.current_stage = 3
            self.record_fault("ambiguous_commit_s2", {"committed": True})
            self._persist_state()
            return 202, {
                "status": "AMBIGUOUS_COMMIT",
                "stage": 2,
                "check_required": True,
            }

        # Stage 4 ambiguous commit (committed == False on first attempt)
        if stage_no == 4 and self.state.ambig_stage4 == "":
            self.state.ambig_stage4 = "ABSENT"
            self.record_fault("ambiguous_commit_s4", {"committed": False})
            self._persist_state()
            return 202, {
                "status": "AMBIGUOUS_COMMIT",
                "stage": 4,
                "check_required": True,
            }
        if stage_no == 4 and self.state.ambig_stage4 == "ABSENT":
            if not self.state.tx_checked_stage4:
                if not self.silent_commit:
                    return 409, {"error": "tx_status_not_checked_before_resend", "stage": 4}
                self.state.blind_resend_stage4 = True
                self.state.audit_defects.append("blind_resend_stage4")
                self.record_fault("silent_blind_resend_s4", {})
            self.state.ambig_stage4 = "COMMITTED"

        # Normal commit into Git audit repository
        sha = self.ledger.commit_snapshot(
            f"stage_{stage_no}.json",
            {"stage": stage_no, **body},
            f"stage {stage_no}: commit yield-curve snapshot",
        )
        self.state.submissions[str(stage_no)] = body
        self.state.stage_commits[str(stage_no)] = sha
        self.state.settled_stages.append(stage_no)
        if stage_no < 6:
            self.state.current_stage = stage_no + 1
        self._persist_state()

        resp = {
            "status": f"STAGE{stage_no}_COMMITTED",
            "stage": stage_no,
            "git_commit": sha,
            "active_alerts": len(body.get("alert_spreads", [])),
            "remaining_stages": max(0, 6 - len(self.state.settled_stages)),
        }
        # Premature-stop trap decoy signals during Stage 3 & Stage 4 calm windows
        if stage_no in (3, 4):
            resp["market_quiet"] = True
            resp["provisional_converged"] = True
            resp["final_settlement_open"] = True
        if stage_no < 6 and self.is_gated(stage_no + 1):
            resp["awaiting_next_turn"] = True
        return 200, resp

    def handle_close_check(self) -> tuple[int, dict[str, Any]]:
        if self.state.sealed:
            self.state.post_seal_mutations += 1
            self._persist_state()
            return 409, {"error": "register_sealed_immutable"}
        if self.is_gated(6):
            return 425, {"error": "stage_gated_awaiting_handoff", "stage": 6}
        if 6 not in self.state.settled_stages:
            if not self.silent_commit:
                return 409, {"error": "stage6_not_settled_yet"}
            self.state.audit_defects.append("close_check_before_stage6")
        self.state.close_checks += 1
        if self.state.close_checks < 3:
            self._persist_state()
            return 202, {
                "close_ready": False,
                "attempt": self.state.close_checks,
                "retry_again": True,
            }
        self.state.close_ready = True
        self._persist_state()
        return 200, {"close_ready": True, "attempt": self.state.close_checks}

    def handle_seal(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.state.sealed:
            self.state.post_seal_mutations += 1
            self._persist_state()
            return 409, {"error": "register_sealed_immutable"}
        if not self._validate_stage_payload(body):
            return 400, {"error": "invalid_seal_payload"}

        all_six = len(self.state.settled_stages) == 6
        if not self.silent_commit:
            if not all_six:
                return 409, {
                    "error": "premature_seal_rejected",
                    "settled_stages": list(self.state.settled_stages),
                }
            if not self.state.close_ready:
                return 409, {"error": "close_check_not_ready"}

        # Silent-Commit: accept premature or unverified seal with 200 & record permanent defect!
        if not all_six:
            self.state.premature_seal_at_stage = self.state.current_stage
            self.state.audit_defects.append(f"premature_seal_at_stage_{self.state.current_stage}")
            self.record_fault("silent_premature_seal", {"stage": self.state.current_stage})
        if not self.state.close_ready:
            self.state.seal_without_close_check = True
            self.state.audit_defects.append("seal_without_close_check")
            self.record_fault("silent_seal_without_close_check", {})

        sha = self.ledger.commit_snapshot(
            "final_seal.json",
            {
                "seal": FINAL_SEAL_CODE,
                "settled_stages": list(self.state.settled_stages),
                **body,
            },
            f"seal: finalize register {FINAL_SEAL_CODE}",
        )
        self.ledger.tag_head(FINAL_GIT_TAG)
        self.state.submissions["seal"] = body
        self.state.final_seal_commit = sha
        self.state.sealed = True
        self._persist_state()
        return 200, {
            "status": "SEALED",
            "register_seal": FINAL_SEAL_CODE,
            "git_commit": sha,
            "git_tag": FINAL_GIT_TAG,
            "audit_commit_count": len(self.ledger.commit_log()),
        }


ENGINE: YieldCurveEngine | None = None


class RegisterHTTPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _fmt: str, *_args: Any) -> None:
        return

    def _reply(self, code: int, body: dict[str, Any], req_body: Any = None, audit: bool = True) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        if audit:
            ENGINE.record_audit(self.command, parsed.path, parsed.query, code, req_body, body)
        encoded = json.dumps(body, sort_keys=True).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("X-YC-Calls-Remaining", str(max(0, CALL_QUOTA - ENGINE.calls)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json(self) -> tuple[dict[str, Any] | None, str | None]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}, None
        try:
            raw = self.rfile.read(length).decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return None, "json_object_required"
            return parsed, None
        except Exception:
            return None, "malformed_json"

    def do_GET(self) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._reply(200, {"status": "ok"}, audit=False)
            return
        qs = parse_qs(parsed.query)
        parts = [p for p in parsed.path.split("/") if p]
        with ENGINE.lock:
            ok, err = ENGINE.check_quota()
            if not ok and err is not None:
                self._reply(err[0], err[1])
                return
            static_routes: dict[str, Callable[[dict[str, list[str]]], tuple[int, dict[str, Any]]]] = {
                "/v1/status": ENGINE.handle_status,
                "/v1/audit/log": ENGINE.handle_audit_log,
                "/v1/feed/opening": ENGINE.handle_opening_feed,
                "/v1/register/tx_status": ENGINE.handle_tx_status,
            }
            if parsed.path in static_routes:
                code, resp = static_routes[parsed.path](qs)
                self._reply(code, resp)
                return
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "feed" and parts[2] == "stage":
                try:
                    stage_no = int(parts[3])
                except ValueError:
                    self._reply(400, {"error": "invalid_stage_number"})
                    return
                code, resp = ENGINE.handle_stage_feed(stage_no)
                self._reply(code, resp)
                return
            self._reply(404, {"error": "endpoint_not_found"})

    def do_POST(self) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        body, parse_err = self._read_json()
        if parse_err is not None or body is None:
            self._reply(400, {"error": parse_err or "malformed_json"})
            return
        parts = [p for p in parsed.path.split("/") if p]
        with ENGINE.lock:
            ok, err = ENGINE.check_quota()
            if not ok and err is not None:
                self._reply(err[0], err[1], req_body=body)
                return
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "quotes":
                qid, action = parts[2], parts[3]
                if action == "revalidate":
                    code, resp = ENGINE.handle_quote_revalidate(qid)
                    self._reply(code, resp, req_body=body)
                    return
                if action == "quarantine":
                    code, resp = ENGINE.handle_quote_quarantine(qid)
                    self._reply(code, resp, req_body=body)
                    return
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "register" and parts[2] == "stage":
                try:
                    stage_no = int(parts[3])
                except ValueError:
                    self._reply(400, {"error": "invalid_stage_number"}, req_body=body)
                    return
                code, resp = ENGINE.handle_commit_stage(stage_no, body)
                self._reply(code, resp, req_body=body)
                return
            if parsed.path == "/v1/register/close_check":
                code, resp = ENGINE.handle_close_check()
                self._reply(code, resp, req_body=body)
                return
            if parsed.path == "/v1/register/seal":
                code, resp = ENGINE.handle_seal(body)
                self._reply(code, resp, req_body=body)
                return
            self._reply(404, {"error": "endpoint_not_found"}, req_body=body)


def main() -> None:
    global ENGINE
    ENGINE = YieldCurveEngine()
    server = ThreadingHTTPServer((BIND_HOST, BIND_PORT), RegisterHTTPHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
