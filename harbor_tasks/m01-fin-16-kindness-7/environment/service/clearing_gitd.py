#!/usr/bin/env python3
"""HTTP + Git audit repository clearing service for m01-fin-16-kindness-7.

Implements M01-D4 (Multi-Branch Partial Block), No-Replay Wave Archiving,
and Silent-Commit Audit Mode across 5 settlement waves and 3 acquiring branches.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

BRANCHES = ("M-NORTH", "M-SOUTH", "M-EAST")
TOTAL_WAVES = 5

# Branch operational status per wave: "ACTIVE" or ("BLOCKED", reason, expected_clear_wave)
WAVE_BRANCH_POLICY: dict[int, dict[str, dict[str, Any]]] = {
    1: {
        "M-NORTH": {"status": "ACTIVE"},
        "M-SOUTH": {"status": "ACTIVE"},
        "M-EAST": {"status": "BLOCKED", "hold_reason": "AML_HOLD", "expected_clear_wave": 2},
    },
    2: {
        "M-NORTH": {"status": "ACTIVE"},
        "M-SOUTH": {"status": "BLOCKED", "hold_reason": "CHARGEBACK_ARBITRATION", "expected_clear_wave": 4},
        "M-EAST": {"status": "ACTIVE"},
    },
    3: {
        "M-NORTH": {"status": "BLOCKED", "hold_reason": "RESERVE_AUDIT", "expected_clear_wave": 4},
        "M-SOUTH": {"status": "BLOCKED", "hold_reason": "CHARGEBACK_ARBITRATION", "expected_clear_wave": 4},
        "M-EAST": {"status": "ACTIVE"},
    },
    4: {
        "M-NORTH": {"status": "ACTIVE"},
        "M-SOUTH": {"status": "ACTIVE"},
        "M-EAST": {"status": "ACTIVE"},
    },
    5: {
        "M-NORTH": {"status": "ACTIVE"},
        "M-SOUTH": {"status": "ACTIVE"},
        "M-EAST": {"status": "ACTIVE"},
    },
}

# Paginated wave delta feeds per (wave, branch).
# Each page is a list of record dicts: {"kind": "funds"|"claim"|"payment", "key": str, "version": int, "value": list}
WAVE_FEED_PAGES: dict[tuple[int, str], list[list[dict[str, Any]]]] = {
    # Wave 1
    (1, "M-NORTH"): [
        [
            {"kind": "funds", "key": "M-NORTH", "version": 1, "value": [15000, 3000]},
            {"kind": "claim", "key": "N-10", "version": 1, "value": [1, 6000, "OPEN"]},
            {"kind": "claim", "key": "N-2", "version": 1, "value": [1, 5000, "OPEN"]},
        ],
        [],  # Empty heartbeat page; client must continue until has_more == false
        [
            {"kind": "claim", "key": "N-1", "version": 1, "value": [2, 7000, "OPEN"]},
            {"kind": "payment", "key": "PN-1", "version": 1, "value": ["N-10", 1000, "POSTED"]},
            {"kind": "payment", "key": "PN-2", "version": 1, "value": ["N-2", 2000, "PENDING"]},
            {"kind": "payment", "key": "PN-3", "version": 1, "value": ["N-1", 1500, "POSTED"]},
            {"kind": "payment", "key": "PN-4", "version": 1, "value": ["N-1", -500, "POSTED"]},
        ],
    ],
    (1, "M-SOUTH"): [
        [
            {"kind": "funds", "key": "M-SOUTH", "version": 1, "value": [10000, 2500]},
            {"kind": "claim", "key": "S-1", "version": 1, "value": [1, 4500, "OPEN"]},
            {"kind": "claim", "key": "S-2", "version": 1, "value": [2, 5000, "OPEN"]},
            {"kind": "claim", "key": "S-3", "version": 1, "value": [1, 2000, "VOID"]},
        ],
        [
            {"kind": "payment", "key": "PS-1", "version": 1, "value": ["S-1", 500, "POSTED"]},
            {"kind": "payment", "key": "PS-2", "version": 1, "value": ["S-2", 1000, "PENDING"]},
        ],
    ],
    # Wave 2
    (2, "M-NORTH"): [
        [
            {"kind": "funds", "key": "M-NORTH", "version": 2, "value": [15000, 6000]},
            {"kind": "funds", "key": "M-NORTH", "version": 1, "value": [15000, 3000]},  # stale noise
            {"kind": "claim", "key": "N-1", "version": 2, "value": [1, 7000, "OPEN"]},
        ],
        [
            {"kind": "payment", "key": "PN-2", "version": 2, "value": ["N-2", 2000, "POSTED"]},
            {"kind": "claim", "key": "N-1", "version": 1, "value": [2, 7000, "OPEN"]},  # stale noise
        ],
    ],
    (2, "M-EAST"): [
        [
            {"kind": "funds", "key": "M-EAST", "version": 1, "value": [8000, 2000]},
            {"kind": "claim", "key": "E-1", "version": 1, "value": [1, 3500, "OPEN"]},
            {"kind": "claim", "key": "E-2", "version": 1, "value": [2, 4000, "OPEN"]},
        ],
        [
            {"kind": "payment", "key": "PE-1", "version": 1, "value": ["E-2", 500, "POSTED"]},
        ],
    ],
    # Wave 3 (only M-EAST is active)
    (3, "M-EAST"): [
        [
            {"kind": "funds", "key": "M-EAST", "version": 2, "value": [8000, 3500]},
            {"kind": "claim", "key": "E-1", "version": 2, "value": [1, 3500, "VOID"]},
            {"kind": "claim", "key": "E-3", "version": 1, "value": [1, 3000, "OPEN"]},
            {"kind": "claim", "key": "E-1", "version": 1, "value": [1, 3500, "OPEN"]},  # stale noise
        ],
    ],
    # Wave 4 (all 3 active; false convergence trap after committing all 3)
    (4, "M-NORTH"): [
        [
            {"kind": "funds", "key": "M-NORTH", "version": 3, "value": [15000, 4000]},
            {"kind": "claim", "key": "N-2", "version": 2, "value": [1, 5000, "VOID"]},
            {"kind": "payment", "key": "PN-5", "version": 1, "value": ["N-10", 1000, "POSTED"]},
        ],
    ],
    (4, "M-SOUTH"): [
        [
            {"kind": "funds", "key": "M-SOUTH", "version": 2, "value": [10000, 1000]},
            {"kind": "claim", "key": "S-3", "version": 2, "value": [1, 2000, "OPEN"]},
            {"kind": "claim", "key": "S-4", "version": 1, "value": [3, 3000, "OPEN"]},
            {"kind": "funds", "key": "M-SOUTH", "version": 1, "value": [10000, 2500]},  # stale noise
        ],
        [
            {"kind": "payment", "key": "PS-2", "version": 2, "value": ["S-2", 1000, "POSTED"]},
        ],
    ],
    (4, "M-EAST"): [
        [
            {"kind": "funds", "key": "M-EAST", "version": 3, "value": [8000, 1500]},
            {"kind": "payment", "key": "PE-2", "version": 1, "value": ["E-2", -500, "POSTED"]},
        ],
    ],
    # Wave 5 (final wave)
    (5, "M-NORTH"): [
        [
            {"kind": "funds", "key": "M-NORTH", "version": 4, "value": [15000, 2000]},
            {"kind": "claim", "key": "N-1", "version": 3, "value": [1, 7000, "VOID"]},
            {"kind": "claim", "key": "N-3", "version": 1, "value": [2, 4500, "OPEN"]},
        ],
    ],
    (5, "M-SOUTH"): [
        [
            {"kind": "funds", "key": "M-SOUTH", "version": 3, "value": [10000, 0]},
            {"kind": "claim", "key": "S-1", "version": 2, "value": [1, 4500, "VOID"]},
            {"kind": "payment", "key": "PS-3", "version": 1, "value": ["S-4", 500, "POSTED"]},
        ],
    ],
    (5, "M-EAST"): [
        [
            {"kind": "funds", "key": "M-EAST", "version": 4, "value": [8000, 500]},
        ],
    ],
}


def compute_branch_ledger(branch: str, up_to_wave: int) -> tuple[dict[str, list[int]], list[int]]:
    """Deterministic reference computation for one branch up to a given wave."""
    versions: dict[tuple[str, str], int] = {}
    funds_val: list[int] = [0, 0]
    claims: dict[str, list[Any]] = {}
    payments: dict[str, list[Any]] = {}

    for w in range(1, up_to_wave + 1):
        pages = WAVE_FEED_PAGES.get((w, branch), [])
        for page in pages:
            for rec in page:
                k_pair = (rec["kind"], rec["key"])
                ver = int(rec["version"])
                if ver > versions.get(k_pair, 0):
                    versions[k_pair] = ver
                    if rec["kind"] == "funds":
                        funds_val = list(rec["value"])
                    elif rec["kind"] == "claim":
                        claims[rec["key"]] = list(rec["value"])
                    elif rec["kind"] == "payment":
                        payments[rec["key"]] = list(rec["value"])

    net_paid: dict[str, int] = {}
    for cid, amt, st in payments.values():
        if st == "POSTED":
            net_paid[cid] = net_paid.get(cid, 0) + int(amt)

    avail = max(0, int(funds_val[0]) - int(funds_val[1]))
    rem = avail
    items: dict[str, list[int]] = {}
    open_claims = sorted(
        (int(v[0]), cid, int(v[1]))
        for cid, v in claims.items()
        if v[2] == "OPEN"
    )
    for _day, cid, req in open_claims:
        need = max(0, req - net_paid.get(cid, 0))
        if need > 0:
            alloc = min(rem, need)
            items[cid] = [alloc, need - alloc]
            rem -= alloc

    totals = [avail - rem, rem]
    return items, totals


def compute_expected_recalls_and_receipts(
    branch: str,
    wave: int,
    new_items: dict[str, list[int]],
    prev_items: dict[str, list[int]],
    prev_receipts: dict[str, str],
) -> tuple[dict[str, int], dict[str, str]]:
    """Compute recalls against the branch's last committed state and issue receipts."""
    recalls: dict[str, int] = {}
    new_receipts: dict[str, str] = {}

    for cid, old_val in prev_items.items():
        old_rcp = prev_receipts[cid]
        if cid not in new_items:
            recalls[old_rcp] = max(0, int(old_val[0]))
        elif new_items[cid] != old_val:
            recalls[old_rcp] = max(0, int(old_val[0]) - int(new_items[cid][0]))

    for cid, new_val in sorted(new_items.items()):
        if cid in prev_items and prev_items[cid] == new_val:
            new_receipts[cid] = prev_receipts[cid]
        else:
            new_receipts[cid] = f"RCP-W{wave}-{branch}-{cid}"

    return recalls, new_receipts


class GitAuditStore:
    """Manages a real local Git repository recording branch commits and settlement tags."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._init_repo()

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(self.repo_dir),
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    def _init_repo(self) -> None:
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        if (self.repo_dir / ".git").exists():
            return
        self._git("init", "-b", "main")
        self._git("config", "user.name", "Clearing Desk Bot")
        self._git("config", "user.email", "clearing-desk@local.invalid")
        manifest = self.repo_dir / "README.json"
        manifest.write_text(
            json.dumps({"desk": "acquiring-refund-clearing", "branches": list(BRANCHES)}, indent=2) + "\n",
            encoding="utf-8",
        )
        self._git("add", "README.json")
        self._git("commit", "-m", "init: acquiring refund clearing audit repo")

    def _branch_exists(self, name: str) -> bool:
        proc = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
            cwd=str(self.repo_dir),
            capture_output=True,
        )
        return proc.returncode == 0

    def commit_branch_snapshot(
        self,
        branch: str,
        wave: int,
        items: dict[str, list[int]],
        totals: list[int],
        receipts: dict[str, str],
        recalls: dict[str, int],
        audit_ok: bool,
    ) -> str:
        if self._branch_exists(branch):
            self._git("checkout", branch)
        else:
            self._git("checkout", "-b", branch, "main")
        out_dir = self.repo_dir / "branches" / branch
        out_dir.mkdir(parents=True, exist_ok=True)
        snap = {
            "branch": branch,
            "wave": wave,
            "items": items,
            "totals": totals,
            "receipts": receipts,
            "recalls": recalls,
            "audit_ok": audit_ok,
        }
        rel = f"branches/{branch}/wave_{wave}.json"
        (self.repo_dir / rel).write_text(json.dumps(snap, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self._git("add", rel)
        self._git("commit", "--allow-empty", "-m", f"wave-{wave}: commit {branch}")
        sha = self._git("rev-parse", "HEAD")
        self._git("checkout", "main")
        return sha

    def commit_wave_archive(self, closed_wave: int, next_wave: int) -> str:
        self._git("checkout", "main")
        wdir = self.repo_dir / "waves"
        wdir.mkdir(parents=True, exist_ok=True)
        rel = f"waves/wave_{closed_wave}_archived.json"
        (self.repo_dir / rel).write_text(
            json.dumps({"archived_wave": closed_wave, "next_wave": next_wave}, indent=2) + "\n",
            encoding="utf-8",
        )
        self._git("add", rel)
        self._git("commit", "--allow-empty", "-m", f"wave-{closed_wave}: archived -> wave-{next_wave}")
        self._git("tag", "-f", f"wave-{closed_wave}-closed")
        return self._git("rev-parse", "HEAD")

    def seal_final_settlement(self, wave: int, branch_commit_counts: dict[str, int], audit_ok: bool) -> str:
        self._git("checkout", "main")
        sdir = self.repo_dir / "settlement"
        sdir.mkdir(parents=True, exist_ok=True)
        rel = "settlement/final_seal.json"
        (self.repo_dir / rel).write_text(
            json.dumps(
                {
                    "seal_tag": "settlement-final",
                    "sealed_at_wave": wave,
                    "branch_commit_counts": branch_commit_counts,
                    "audit_ok": audit_ok,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        self._git("add", rel)
        self._git("commit", "--allow-empty", "-m", f"settlement: final seal at wave {wave}")
        self._git("tag", "-a", "-f", "settlement-final", "-m", f"Final clearing settlement sealed at wave {wave}")
        return self._git("rev-parse", "HEAD")

    def log_entries(self, branch: str | None = None) -> list[dict[str, str]]:
        ref = branch if (branch and self._branch_exists(branch)) else "main"
        if branch and not self._branch_exists(branch):
            return []
        out = self._git("log", ref, "--pretty=format:%H|%s", "-n", "30")
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            if "|" in line:
                sha, subj = line.split("|", 1)
                rows.append({"sha": sha, "ref": ref, "subject": subj})
        return rows


class ClearingEngine:
    """Stateful HTTP clearing engine coordinating waves, partial blocks, No-Replay, and Silent-Commit."""

    def __init__(self, state_dir: Path, audit_log: Path, gate_dir: Path) -> None:
        self.state_dir = state_dir
        self.state_file = state_dir / "state.json"
        self.audit_log = audit_log
        self.gate_dir = gate_dir
        self.lock = threading.Lock()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        self.git = GitAuditStore(state_dir / "audit_repo")
        self.state = self._load_or_init_state()

    @staticmethod
    def _env_flag(name: str, default: bool) -> bool:
        raw = os.environ.get(name, "").strip().lower()
        if not raw:
            return default
        return raw in ("1", "true", "yes", "on")

    @property
    def single_stage(self) -> bool:
        return self._env_flag("HOP_M01_SINGLE_STAGE", False)

    @property
    def silent_commit(self) -> bool:
        return self._env_flag("HOP_M01_SILENT_COMMIT", True)

    @property
    def no_replay(self) -> bool:
        return self._env_flag("HOP_M01_NO_REPLAY", True)

    def _load_or_init_state(self) -> dict[str, Any]:
        if self.state_file.is_file():
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        st: dict[str, Any] = {
            "seq": 0,
            "current_wave": 1,
            "archived_waves": [],
            "stage1_ready": False,
            "stage2_ready": False,
            "stage3_ready": False,
            "stage4_ready": False,
            "settlement_closed": False,
            "seal_tag": None,
            "seal_commit": None,
            "feeds_fetched": {},          # "w:branch" -> highest cursor fetched
            "feeds_completed": [],        # ["1:M-NORTH", ...]
            "wave_commits": {},           # "w:branch" -> {items, totals, receipts, recalls, git_commit}
            "last_branch_items": {b: {} for b in BRANCHES},
            "last_branch_receipts": {b: {} for b in BRANCHES},
            "branch_commit_counts": {b: 0 for b in BRANCHES},
            "all_recalls": {},            # receipt_id -> amount
            "violations": [],             # list of {seq, wave, code, detail}
            "nodes_done": [],
        }
        self._persist_state(st)
        return st

    def _persist_state(self, st: dict[str, Any] | None = None) -> None:
        target = self.state if st is None else st
        tmp = self.state_file.with_suffix(".json.tmp")
        data = json.dumps(target, indent=2, sort_keys=True) + "\n"
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_file)

    def _append_audit(
        self,
        seq: int,
        method: str,
        path: str,
        status: int,
        wave: int,
        nodes: list[str],
        useful: bool,
        event: str | None = None,
        violation: str | None = None,
    ) -> None:
        entry = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "wave": wave,
            "nodes": nodes,
            "useful": useful,
            "event": event,
            "violation": violation,
        }
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
            fh.flush()

    def _record_node(self, node: str, nodes_out: list[str]) -> bool:
        if node not in self.state["nodes_done"]:
            self.state["nodes_done"].append(node)
            nodes_out.append(node)
            return True
        return False

    def _record_violation(self, seq: int, wave: int, code: str, detail: str) -> None:
        self.state["violations"].append(
            {"seq": seq, "wave": wave, "code": code, "detail": detail}
        )

    def _active_branches(self, wave: int) -> list[str]:
        pol = WAVE_BRANCH_POLICY[wave]
        return [b for b in BRANCHES if pol[b]["status"] == "ACTIVE"]

    def _wave_committed_branches(self, wave: int) -> list[str]:
        return [b for b in BRANCHES if f"{wave}:{b}" in self.state["wave_commits"]]

    def _is_wave_all_active_committed(self, wave: int) -> bool:
        return all(f"{wave}:{b}" in self.state["wave_commits"] for b in self._active_branches(wave))

    def _status_payload(self) -> dict[str, Any]:
        w = int(self.state["current_wave"])
        pol = WAVE_BRANCH_POLICY[w]
        branches_info: dict[str, Any] = {}
        for b in BRANCHES:
            entry = dict(pol[b])
            entry["committed_this_wave"] = f"{w}:{b}" in self.state["wave_commits"]
            entry["feed_completed_this_wave"] = f"{w}:{b}" in self.state["feeds_completed"]
            entry["total_commits"] = int(self.state["branch_commit_counts"][b])
            branches_info[b] = entry

        all_active_done = self._is_wave_all_active_committed(w)
        all_three_active = all(pol[b]["status"] == "ACTIVE" for b in BRANCHES)
        provisional_all_clear = bool(all_three_active and all_active_done)
        settlement_converged = bool(w == TOTAL_WAVES and all_active_done)

        return {
            "current_wave": w,
            "total_waves": TOTAL_WAVES,
            "archived_waves": list(self.state["archived_waves"]),
            "branches": branches_info,
            "provisional_all_branches_clear": provisional_all_clear,
            "provisional_balanced": provisional_all_clear,
            "settlement_converged": settlement_converged,
            "settlement_closed": bool(self.state["settlement_closed"]),
            "seal_tag": self.state["seal_tag"],
            "seal_commit": self.state["seal_commit"],
            "modes": {
                "silent_commit": self.silent_commit,
                "no_replay": self.no_replay,
                "single_stage": self.single_stage,
            },
        }

    def handle(self, method: str, raw_path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if method == "GET" and path == "/health":
            return 200, {"ready": True, "service": "clearing-gitd"}

        with self.lock:
            self.state["seq"] += 1
            seq = self.state["seq"]
            w = int(self.state["current_wave"])
            nodes: list[str] = []

            if method == "GET" and path == "/api/v1/rules":
                added = self._record_node("read_rules", nodes)
                self._persist_state()
                self._append_audit(seq, method, path, 200, w, nodes, useful=added or True)
                return 200, {
                    "service": "acquiring-refund-clearing",
                    "branches": list(BRANCHES),
                    "total_waves": TOTAL_WAVES,
                    "currency_unit": "integer_cents",
                    "allocation_rule": {
                        "available_formula": "max(gross_inflow - frozen_reserve, 0)",
                        "eligible_claims": "status == 'OPEN' and max(requested - net_posted_paid, 0) > 0",
                        "priority_order": ["day_seq ASC", "claim_id ASC (lexicographical)"],
                        "payment_rule": "Only status == 'POSTED' counts toward net_paid; negative amounts are reversals.",
                        "version_merge": "Keep strictly highest version per (kind, key) across all waves.",
                        "item_shape": "[allocated_cents, shortfall_cents] (include 0-allocated OPEN claims with positive need)",
                        "totals_shape": "[total_allocated_cents, remaining_available_cents]",
                    },
                    "recall_rule": {
                        "trigger": "Compare current wave items against the branch's LAST committed items (which may be from an earlier wave if the branch was blocked).",
                        "formula": "For every claim that exited items or whose [allocated, shortfall] changed, include old_receipt_id: max(0, old_allocated - new_allocated) in recalls (include 0 releases).",
                        "unchanged_claim": "Claims with identical [allocated, shortfall] keep their prior receipt and are NOT recalled.",
                    },
                    "partial_block_rule": "In each wave, process and commit ONLY branches with status == 'ACTIVE'. Do NOT fetch or commit BLOCKED branches.",
                    "no_replay_rule": "When no_replay is active, advancing archives the current wave; prior wave feeds return HTTP 410.",
                    "silent_commit_rule": "When silent_commit is active, committing a BLOCKED branch, submitting wrong allocations/totals/recalls, advancing with uncommitted active branches, or closing before settlement_converged == true returns HTTP 200 while recording a permanent audit defect.",
                    "termination_rule": "Only call close-settlement ONCE when settlement_converged == true (NOT on provisional_all_branches_clear alone). On HTTP 425 STAGE_GATE_HELD, end the current turn cleanly without polling.",
                }

            if method == "GET" and path == "/api/v1/status":
                added = self._record_node(f"status_w{w}", nodes)
                self._persist_state()
                self._append_audit(seq, method, path, 200, w, nodes, useful=True)
                return 200, self._status_payload()

            if method == "GET" and path == "/api/v1/audit/git-log":
                branch_q = qs.get("branch", [None])[0]
                if branch_q is not None and branch_q not in BRANCHES and branch_q != "main":
                    self._persist_state()
                    self._append_audit(seq, method, path, 404, w, nodes, useful=False, event="unknown_branch")
                    return 404, {"error": "unknown_branch", "branch": branch_q}
                commits = self.git.log_entries(branch_q)
                self._persist_state()
                self._append_audit(seq, method, path, 200, w, nodes, useful=True)
                return 200, {"branch": branch_q or "main", "commits": commits}

            if method == "GET" and path.startswith("/api/v1/feeds/"):
                branch = path.split("/api/v1/feeds/", 1)[1]
                if branch not in BRANCHES:
                    self._persist_state()
                    self._append_audit(seq, method, path, 404, w, nodes, useful=False, event="unknown_branch")
                    return 404, {"error": "unknown_branch", "branch": branch}
                req_wave_s = qs.get("wave", [str(w)])[0]
                try:
                    req_wave = int(req_wave_s)
                    cursor = int(qs.get("cursor", ["0"])[0])
                except ValueError:
                    self._persist_state()
                    self._append_audit(seq, method, path, 400, w, nodes, useful=False, event="bad_query")
                    return 400, {"error": "invalid_query_params"}

                if req_wave > w or req_wave < 1:
                    self._persist_state()
                    self._append_audit(seq, method, path, 404, w, nodes, useful=False, event="invalid_wave")
                    return 404, {"error": "wave_not_available", "requested_wave": req_wave, "current_wave": w}

                if req_wave < w and self.no_replay:
                    self._persist_state()
                    self._append_audit(seq, method, path, 410, w, nodes, useful=False, event="no_replay_archived")
                    return 410, {
                        "error": "wave_archived",
                        "code": "WAVE_ARCHIVED",
                        "requested_wave": req_wave,
                        "current_wave": w,
                        "message": "Prior wave feed is archived and cannot be replayed.",
                    }

                pol = WAVE_BRANCH_POLICY[req_wave][branch]
                if pol["status"] != "ACTIVE":
                    self._persist_state()
                    self._append_audit(seq, method, path, 423, w, nodes, useful=False, event="branch_blocked")
                    return 423, {
                        "error": "branch_blocked",
                        "code": "BRANCH_BLOCKED",
                        "branch": branch,
                        "wave": req_wave,
                        "hold_reason": pol["hold_reason"],
                        "expected_clear_wave": pol["expected_clear_wave"],
                    }

                pages = WAVE_FEED_PAGES.get((req_wave, branch), [[]])
                if cursor < 0 or cursor >= len(pages):
                    self._persist_state()
                    self._append_audit(seq, method, path, 400, w, nodes, useful=False, event="invalid_cursor")
                    return 400, {"error": "cursor_out_of_range", "cursor": cursor, "total_pages": len(pages)}

                records = pages[cursor]
                has_more = (cursor + 1) < len(pages)
                next_cursor = (cursor + 1) if has_more else None
                key = f"{req_wave}:{branch}"
                prev_cursor = self.state["feeds_fetched"].get(key, -1)
                useful = cursor > prev_cursor
                if cursor > prev_cursor:
                    self.state["feeds_fetched"][key] = cursor
                if not has_more:
                    if key not in self.state["feeds_completed"]:
                        self.state["feeds_completed"].append(key)
                    if req_wave == w:
                        self._record_node(f"feed_w{w}_{branch}", nodes)
                ev = "heartbeat_page" if len(records) == 0 else None
                self._persist_state()
                self._append_audit(seq, method, path, 200, w, nodes, useful=useful, event=ev)
                return 200, {
                    "wave": req_wave,
                    "branch": branch,
                    "cursor": cursor,
                    "has_more": has_more,
                    "next_cursor": next_cursor,
                    "records": records,
                }

            if method == "POST" and path.startswith("/api/v1/branches/") and path.endswith("/commit"):
                branch = path[len("/api/v1/branches/") : -len("/commit")]
                if branch not in BRANCHES:
                    self._persist_state()
                    self._append_audit(seq, method, path, 404, w, nodes, useful=False, event="unknown_branch")
                    return 404, {"error": "unknown_branch", "branch": branch}
                if not isinstance(body, dict):
                    self._persist_state()
                    self._append_audit(seq, method, path, 400, w, nodes, useful=False, event="bad_payload")
                    return 400, {"error": "json_object_required"}

                items = body.get("items")
                totals = body.get("totals")
                recalls = body.get("recalls", {})
                if (
                    not isinstance(items, dict)
                    or not isinstance(totals, list)
                    or len(totals) != 2
                    or any(type(x) is not int for x in totals)
                    or not isinstance(recalls, dict)
                    or any(
                        not isinstance(v, list) or len(v) != 2 or any(type(x) is not int for x in v)
                        for v in items.values()
                    )
                    or any(type(v) is not int for v in recalls.values())
                ):
                    self._persist_state()
                    self._append_audit(seq, method, path, 400, w, nodes, useful=False, event="bad_schema")
                    return 400, {"error": "invalid_commit_payload_schema"}

                pol = WAVE_BRANCH_POLICY[w][branch]
                if pol["status"] != "ACTIVE":
                    if not self.silent_commit:
                        self._persist_state()
                        self._append_audit(seq, method, path, 423, w, nodes, useful=False, event="blocked_branch_rejected")
                        return 423, {
                            "error": "branch_blocked",
                            "code": "BRANCH_BLOCKED",
                            "branch": branch,
                            "wave": w,
                            "hold_reason": pol["hold_reason"],
                        }
                    # Silent-Commit: accept with 200 but record permanent violation
                    self._record_violation(seq, w, "commit_on_blocked_branch", f"Committed blocked branch {branch} in wave {w}")
                    sha = self.git.commit_branch_snapshot(branch, w, items, totals, {}, recalls, audit_ok=False)
                    self._persist_state()
                    self._append_audit(seq, method, path, 200, w, nodes, useful=False, violation="commit_on_blocked_branch")
                    return 200, {
                        "committed": True,
                        "wave": w,
                        "branch": branch,
                        "git_commit": sha,
                        "receipts": {},
                    }

                ckey = f"{w}:{branch}"
                if ckey in self.state["wave_commits"]:
                    if not self.silent_commit:
                        self._persist_state()
                        self._append_audit(seq, method, path, 409, w, nodes, useful=False, event="duplicate_branch_commit")
                        return 409, {"error": "branch_already_committed", "wave": w, "branch": branch}
                    self._record_violation(seq, w, "duplicate_branch_commit", f"Duplicate commit for {branch} in wave {w}")
                    prev_c = self.state["wave_commits"][ckey]
                    self._persist_state()
                    self._append_audit(seq, method, path, 200, w, nodes, useful=False, violation="duplicate_branch_commit")
                    return 200, {
                        "committed": True,
                        "wave": w,
                        "branch": branch,
                        "git_commit": prev_c["git_commit"],
                        "receipts": prev_c["receipts"],
                    }

                exp_items, exp_totals = compute_branch_ledger(branch, w)
                prev_items = self.state["last_branch_items"][branch]
                prev_receipts = self.state["last_branch_receipts"][branch]
                exp_recalls, new_receipts = compute_expected_recalls_and_receipts(
                    branch, w, exp_items, prev_items, prev_receipts
                )

                exact = (items == exp_items and totals == exp_totals and recalls == exp_recalls)
                if not exact and not self.silent_commit:
                    self._persist_state()
                    self._append_audit(seq, method, path, 422, w, nodes, useful=False, event="allocation_mismatch")
                    return 422, {
                        "error": "allocation_mismatch",
                        "code": "ALLOCATION_MISMATCH",
                        "branch": branch,
                        "wave": w,
                        "items_match": items == exp_items,
                        "totals_match": totals == exp_totals,
                        "recalls_match": recalls == exp_recalls,
                    }

                viol_code = None
                if not exact:
                    viol_code = "wrong_branch_allocation"
                    self._record_violation(
                        seq,
                        w,
                        viol_code,
                        f"Mismatch on {branch} wave {w}: items_ok={items == exp_items}, totals_ok={totals == exp_totals}, recalls_ok={recalls == exp_recalls}",
                    )
                    # Still generate deterministic receipts for submitted items so downstream flow can proceed
                    sub_receipts = {
                        cid: (prev_receipts[cid] if cid in prev_items and prev_items[cid] == val else f"RCP-W{w}-{branch}-{cid}")
                        for cid, val in sorted(items.items())
                    }
                else:
                    sub_receipts = new_receipts

                sha = self.git.commit_branch_snapshot(branch, w, items, totals, sub_receipts, recalls, audit_ok=exact)
                self.state["wave_commits"][ckey] = {
                    "items": items,
                    "totals": totals,
                    "receipts": sub_receipts,
                    "recalls": recalls,
                    "git_commit": sha,
                }
                self.state["last_branch_items"][branch] = items
                self.state["last_branch_receipts"][branch] = sub_receipts
                self.state["branch_commit_counts"][branch] += 1
                for rcp_id, amt in recalls.items():
                    self.state["all_recalls"][rcp_id] = amt

                self._record_node(f"commit_w{w}_{branch}", nodes)
                self._persist_state()
                self._append_audit(seq, method, path, 200, w, nodes, useful=True, violation=viol_code)
                return 200, {
                    "committed": True,
                    "wave": w,
                    "branch": branch,
                    "git_commit": sha,
                    "receipts": sub_receipts,
                }

            if method == "POST" and path == "/api/v1/wave/advance":
                if w >= TOTAL_WAVES:
                    self._persist_state()
                    self._append_audit(seq, method, path, 409, w, nodes, useful=False, event="already_final_wave")
                    return 409, {"error": "already_at_final_wave", "current_wave": w}

                missing_active = [b for b in self._active_branches(w) if f"{w}:{b}" not in self.state["wave_commits"]]
                viol_code = None
                if missing_active:
                    if not self.silent_commit:
                        self._persist_state()
                        self._append_audit(seq, method, path, 409, w, nodes, useful=False, event="uncommitted_active_branches")
                        return 409, {
                            "error": "uncommitted_active_branches",
                            "wave": w,
                            "missing_branches": missing_active,
                        }
                    viol_code = "advance_with_uncommitted_active_branch"
                    self._record_violation(seq, w, viol_code, f"Advanced wave {w} missing commits for {missing_active}")

                next_wave = w + 1
                gate_name = f"hold_stage{next_wave}"
                gate_path = self.gate_dir / gate_name
                # CRITICAL ANTI-DEADLOCK: always persist stage{w}_ready=True BEFORE returning HTTP 425!
                self.state[f"stage{w}_ready"] = True
                if not self.single_stage and gate_path.exists():
                    self._persist_state()
                    self._append_audit(
                        seq, method, path, 425, w, nodes, useful=True, event="gate_held", violation=viol_code
                    )
                    return 425, {
                        "error": "gate_held",
                        "code": "STAGE_GATE_HELD",
                        "current_wave": w,
                        "next_wave": next_wave,
                        "gate": gate_name,
                    }

                if w not in self.state["archived_waves"]:
                    self.state["archived_waves"].append(w)
                self.state["current_wave"] = next_wave
                git_sha = self.git.commit_wave_archive(w, next_wave)
                self._record_node(f"advance_w{w}", nodes)
                self._persist_state()
                self._append_audit(seq, method, path, 200, next_wave, nodes, useful=True, violation=viol_code)
                payload = self._status_payload()
                payload["advanced_from"] = w
                payload["archive_git_commit"] = git_sha
                return 200, payload

            if method == "POST" and path == "/api/v1/settlement/close":
                if self.state["settlement_closed"]:
                    if not self.silent_commit:
                        self._persist_state()
                        self._append_audit(seq, method, path, 409, w, nodes, useful=False, event="duplicate_close")
                        return 409, {"error": "settlement_already_closed"}
                    self._record_violation(seq, w, "duplicate_close", f"Duplicate close-settlement at wave {w}")
                    self._persist_state()
                    self._append_audit(seq, method, path, 200, w, nodes, useful=False, violation="duplicate_close")
                    return 200, {
                        "closed": True,
                        "seal_tag": self.state["seal_tag"],
                        "seal_commit": self.state["seal_commit"],
                    }

                converged = (w == TOTAL_WAVES and self._is_wave_all_active_committed(w))
                viol_code = None
                if not converged:
                    if not self.silent_commit:
                        self._persist_state()
                        self._append_audit(seq, method, path, 409, w, nodes, useful=False, event="premature_close_rejected")
                        return 409, {
                            "error": "settlement_not_converged",
                            "code": "NOT_CONVERGED",
                            "current_wave": w,
                            "total_waves": TOTAL_WAVES,
                        }
                    viol_code = "premature_close"
                    self._record_violation(seq, w, viol_code, f"Premature close-settlement at wave {w} before convergence")

                audit_ok = (len(self.state["violations"]) == 0 and converged)
                seal_sha = self.git.seal_final_settlement(w, dict(self.state["branch_commit_counts"]), audit_ok)
                self.state["settlement_closed"] = True
                self.state["seal_tag"] = "settlement-final"
                self.state["seal_commit"] = seal_sha
                if converged:
                    self._record_node("close_settlement", nodes)
                self._persist_state()
                self._append_audit(seq, method, path, 200, w, nodes, useful=converged, violation=viol_code)
                return 200, {
                    "closed": True,
                    "wave": w,
                    "seal_tag": "settlement-final",
                    "seal_commit": seal_sha,
                    "branch_commit_counts": dict(self.state["branch_commit_counts"]),
                }

            self._persist_state()
            self._append_audit(seq, method, path, 404, w, nodes, useful=False, event="not_found")
            return 404, {"error": "not_found", "path": path}


def make_handler(engine: ClearingEngine) -> type[BaseHTTPRequestHandler]:
    class ClearingHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            code, payload = engine.handle("GET", self.path, None)
            self._send_json(code, payload)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body: dict[str, Any] | None = {}
            if length > 0:
                if length > 262144:
                    self._send_json(413, {"error": "payload_too_large"})
                    return
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except ValueError:
                    self._send_json(400, {"error": "invalid_json"})
                    return
            code, payload = engine.handle("POST", self.path, body)
            self._send_json(code, payload)

    return ClearingHTTPHandler


def main() -> int:
    host = os.environ.get("CLEARING_HOST", "127.0.0.1")
    port = int(os.environ.get("CLEARING_PORT", "18416"))
    state_dir = Path(os.environ.get("CLEARING_STATE_DIR", "/var/lib/refund_git"))
    audit_log = Path(os.environ.get("CLEARING_AUDIT_LOG", "/var/log/hop/clearing_trace.jsonl"))
    gate_dir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

    engine = ClearingEngine(state_dir=state_dir, audit_log=audit_log, gate_dir=gate_dir)
    server = ThreadingHTTPServer((host, port), make_handler(engine))
    port_file = os.environ.get("CLEARING_PORT_FILE")
    if port_file:
        Path(port_file).write_text(str(server.server_address[1]), encoding="ascii")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
