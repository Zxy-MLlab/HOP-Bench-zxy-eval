"""Domain engine and SQLite persistence for m01-sec-19-ricardoyang210-glitch."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterator

RELEASE_ID = "DEP-PATCH-WAVE-2026-19"
CALL_BUDGET = 40
TOTAL_RUNNER_SLOTS = 80
MAX_WAVES = 3
DONOR_POLICY_NAME = "highest_idle_surplus_then_lexicographical_repo_id"


class WaveStatus(str, Enum):
    ACTIVE = "ACTIVE"
    CONVERGED = "CONVERGED"
    RELEASED = "RELEASED"


class RegressionStage(str, Enum):
    PENDING = "PENDING"
    PINNED = "PINNED"
    VERIFIED = "VERIFIED"


@dataclass(frozen=True)
class RepoRecord:
    repo_id: str
    runtime: str
    runner_slots: int
    required_slots: int

    @property
    def idle_surplus(self) -> int:
        return self.runner_slots - self.required_slots

    def to_public_dict(self) -> dict:
        return {
            "repo_id": self.repo_id,
            "runtime": self.runtime,
            "runner_slots": self.runner_slots,
            "required_slots": self.required_slots,
            "idle_surplus": self.idle_surplus,
        }


@dataclass(frozen=True)
class RegressionSpec:
    wave_num: int
    cve_id: str
    target_repo: str
    patched_pkg: str
    extra_slots: int


@dataclass(frozen=True)
class EngineOutcome:
    http_status: int
    payload: dict
    audit_detail: dict


SEED_REPOS: tuple[RepoRecord, ...] = (
    RepoRecord("SVC-AUTH-GATEWAY", "go-1.23", 12, 12),
    RepoRecord("SVC-BILLING-CORE", "rust-1.82", 10, 10),
    RepoRecord("SVC-CHECKOUT-API", "node-22", 10, 10),
    RepoRecord("SVC-SEARCH-INDEX", "java-21", 8, 8),
    RepoRecord("SVC-NOTIFY-WORKER", "python-3.12", 8, 8),
    RepoRecord("SVC-DOCS-PORTAL", "node-22", 10, 6),
    RepoRecord("SVC-ANALYTICS-ETL", "python-3.12", 12, 6),
    RepoRecord("SVC-SANDBOX-MOCK", "go-1.23", 10, 4),
)

SEED_REGRESSIONS: tuple[RegressionSpec, ...] = (
    RegressionSpec(1, "CVE-W1-01", "SVC-AUTH-GATEWAY", "openssl-sys@0.9.104", 3),
    RegressionSpec(1, "CVE-W1-02", "SVC-BILLING-CORE", "h2-grpc@0.4.7", 3),
    RegressionSpec(2, "CVE-W2-01", "SVC-CHECKOUT-API", "undici-tls@6.21.1", 3),
    RegressionSpec(2, "CVE-W2-02", "SVC-SEARCH-INDEX", "netty-codec@4.1.115", 2),
    RegressionSpec(3, "CVE-W3-01", "SVC-NOTIFY-WORKER", "cryptography@44.0.1", 2),
)

DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS dep_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS repos (
        repo_id TEXT PRIMARY KEY,
        runtime TEXT NOT NULL,
        runner_slots INTEGER NOT NULL,
        required_slots INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cve_regressions (
        cve_id TEXT PRIMARY KEY,
        wave_num INTEGER NOT NULL,
        target_repo TEXT NOT NULL,
        patched_pkg TEXT NOT NULL,
        extra_slots INTEGER NOT NULL,
        unlocked INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'PENDING'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runner_reallocations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        wave_num INTEGER NOT NULL,
        cve_id TEXT NOT NULL,
        from_repo TEXT NOT NULL,
        to_repo TEXT NOT NULL,
        slots INTEGER NOT NULL
    )
    """,
)


class DepPatchEngine:
    """Transactional domain engine backing the WSGI patch-wave service."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_file = log_dir / "dep_audit.jsonl"
        self._guard = threading.RLock()
        self._seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_schema()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _bootstrap_schema(self) -> None:
        with self._transaction() as conn:
            for stmt in DDL_STATEMENTS:
                conn.execute(stmt)
            existing = conn.execute("SELECT COUNT(*) FROM dep_meta").fetchone()[0]
            if existing == 0:
                defaults = (
                    ("release_id", RELEASE_ID),
                    ("current_wave", "1"),
                    ("max_waves", str(MAX_WAVES)),
                    ("calls_used", "0"),
                    ("call_budget", str(CALL_BUDGET)),
                    ("budget_exceeded", "0"),
                    ("converged", "0"),
                    ("released", "0"),
                    ("release_digest", ""),
                )
                conn.executemany("INSERT INTO dep_meta(k, v) VALUES (?, ?)", defaults)
                conn.executemany(
                    "INSERT INTO repos(repo_id, runtime, runner_slots, required_slots) VALUES (?, ?, ?, ?)",
                    [(r.repo_id, r.runtime, r.runner_slots, r.required_slots) for r in SEED_REPOS],
                )
                conn.executemany(
                    "INSERT INTO cve_regressions(cve_id, wave_num, target_repo, patched_pkg, extra_slots, unlocked, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            item.cve_id,
                            item.wave_num,
                            item.target_repo,
                            item.patched_pkg,
                            item.extra_slots,
                            1 if item.wave_num == 1 else 0,
                            RegressionStage.PENDING.value,
                        )
                        for item in SEED_REGRESSIONS
                    ],
                )

    def _read_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {row["k"]: row["v"] for row in conn.execute("SELECT k, v FROM dep_meta")}

    def _write_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("UPDATE dep_meta SET v = ? WHERE k = ?", (value, key))

    def _wave_status(self, meta: dict[str, str]) -> WaveStatus:
        if meta.get("released") == "1":
            return WaveStatus.RELEASED
        if meta.get("converged") == "1":
            return WaveStatus.CONVERGED
        return WaveStatus.ACTIVE

    def _fetch_repos(self, conn: sqlite3.Connection) -> list[RepoRecord]:
        cur = conn.execute(
            "SELECT repo_id, runtime, runner_slots, required_slots FROM repos ORDER BY repo_id"
        )
        return [
            RepoRecord(
                repo_id=r["repo_id"],
                runtime=r["runtime"],
                runner_slots=int(r["runner_slots"]),
                required_slots=int(r["required_slots"]),
            )
            for r in cur.fetchall()
        ]

    def _repo_slot_map(self, conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
        return {
            rec.repo_id: {
                "runner_slots": rec.runner_slots,
                "required_slots": rec.required_slots,
            }
            for rec in self._fetch_repos(conn)
        }

    def _digest_for_release(self, conn: sqlite3.Connection) -> str:
        slots = self._repo_slot_map(conn)
        joined = ",".join(
            f"{rid}:{vals['runner_slots']}:{vals['required_slots']}"
            for rid, vals in sorted(slots.items())
        )
        raw = f"{RELEASE_ID}|{MAX_WAVES}|{joined}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def _append_audit(
        self,
        method: str,
        path: str,
        body: dict,
        status: int,
        wave: int,
        calls_used: int,
        detail: dict,
    ) -> None:
        self._seq += 1
        entry = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "body": body,
            "status": status,
            "wave": wave,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_file.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")

    def execute_metered(
        self,
        method: str,
        path: str,
        body: dict,
        action,
    ) -> tuple[int, dict]:
        with self._guard:
            with self._transaction() as conn:
                meta = self._read_meta(conn)
                wave = int(meta["current_wave"])
                next_calls = int(meta["calls_used"]) + 1
                self._write_meta(conn, "calls_used", str(next_calls))

                if next_calls > CALL_BUDGET:
                    self._write_meta(conn, "budget_exceeded", "1")
                    exceeded = {
                        "error": "call_budget_exceeded",
                        "calls_used": next_calls,
                        "call_budget": CALL_BUDGET,
                    }
                    self._append_audit(method, path, body, 429, wave, next_calls, exceeded)
                    return 429, exceeded

                outcome: EngineOutcome = action(self, conn, meta, body)
                self._append_audit(
                    method,
                    path,
                    body,
                    outcome.http_status,
                    wave,
                    next_calls,
                    outcome.audit_detail,
                )
                return outcome.http_status, outcome.payload

    # ---- Route action handlers ----

    def op_manifest(self, conn: sqlite3.Connection, meta: dict[str, str], _body: dict) -> EngineOutcome:
        state = self._wave_status(meta)
        payload = {
            "release_id": RELEASE_ID,
            "current_wave": int(meta["current_wave"]),
            "max_waves": MAX_WAVES,
            "total_runner_slots": TOTAL_RUNNER_SLOTS,
            "call_budget": CALL_BUDGET,
            "calls_used": int(meta["calls_used"]),
            "donor_policy": DONOR_POLICY_NAME,
            "converged": state in (WaveStatus.CONVERGED, WaveStatus.RELEASED),
            "released": state is WaveStatus.RELEASED,
        }
        return EngineOutcome(200, payload, {"release_id": RELEASE_ID})

    def op_repos(self, conn: sqlite3.Connection, meta: dict[str, str], _body: dict) -> EngineOutcome:
        repos = [rec.to_public_dict() for rec in self._fetch_repos(conn)]
        return EngineOutcome(
            200,
            {"wave": int(meta["current_wave"]), "repos": repos},
            {"count": len(repos)},
        )

    def op_regressions(self, conn: sqlite3.Connection, meta: dict[str, str], _body: dict) -> EngineOutcome:
        wave = int(meta["current_wave"])
        cur = conn.execute(
            "SELECT cve_id, wave_num, target_repo, patched_pkg, extra_slots, status "
            "FROM cve_regressions WHERE unlocked = 1 AND wave_num = ? ORDER BY cve_id",
            (wave,),
        )
        items = [dict(row) for row in cur.fetchall()]
        return EngineOutcome(
            200,
            {"wave": wave, "regressions": items},
            {"count": len(items)},
        )

    def op_pin_patch(self, conn: sqlite3.Connection, meta: dict[str, str], body: dict) -> EngineOutcome:
        wave = int(meta["current_wave"])
        cve_id = str(body.get("cve_id", "")).strip()
        row = conn.execute("SELECT * FROM cve_regressions WHERE cve_id = ?", (cve_id,)).fetchone()
        if row is None or int(row["unlocked"]) != 1 or int(row["wave_num"]) != wave:
            return EngineOutcome(
                404,
                {"error": "cve_not_available_in_current_wave", "cve_id": cve_id},
                {"error": "not_available"},
            )
        if row["status"] != RegressionStage.PENDING.value:
            return EngineOutcome(
                409,
                {"error": "cve_already_processed", "status": row["status"]},
                {"error": "duplicate"},
            )

        extra = int(row["extra_slots"])
        target = row["target_repo"]
        conn.execute(
            "UPDATE cve_regressions SET status = ? WHERE cve_id = ?",
            (RegressionStage.PINNED.value, cve_id),
        )
        conn.execute(
            "UPDATE repos SET required_slots = required_slots + ? WHERE repo_id = ?",
            (extra, target),
        )
        repo_row = conn.execute(
            "SELECT runner_slots, required_slots FROM repos WHERE repo_id = ?", (target,)
        ).fetchone()
        payload = {
            "cve_id": cve_id,
            "target_repo": target,
            "extra_slots": extra,
            "status": RegressionStage.PINNED.value,
            "repo_runner_slots": int(repo_row["runner_slots"]),
            "repo_required_slots": int(repo_row["required_slots"]),
        }
        return EngineOutcome(200, payload, {"cve_id": cve_id, "target_repo": target})

    def op_reallocate_runners(self, conn: sqlite3.Connection, meta: dict[str, str], body: dict) -> EngineOutcome:
        wave = int(meta["current_wave"])
        cve_id = str(body.get("cve_id", "")).strip()
        donor_id = str(body.get("from_repo", "")).strip()
        slots = int(body.get("slots", 0))

        row = conn.execute("SELECT * FROM cve_regressions WHERE cve_id = ?", (cve_id,)).fetchone()
        if row is None or int(row["unlocked"]) != 1 or int(row["wave_num"]) != wave:
            return EngineOutcome(
                404,
                {"error": "cve_not_available", "cve_id": cve_id},
                {"error": "not_available"},
            )
        if row["status"] != RegressionStage.PINNED.value:
            return EngineOutcome(
                409,
                {"error": "must_pin_patch_first", "status": row["status"]},
                {"error": "wrong_state"},
            )
        expected_slots = int(row["extra_slots"])
        if slots != expected_slots:
            return EngineOutcome(
                400,
                {"error": "slots_must_match_extra_slots", "expected": expected_slots},
                {"error": "bad_slots"},
            )

        target = row["target_repo"]
        candidates = [
            rec
            for rec in self._fetch_repos(conn)
            if rec.repo_id != target and rec.idle_surplus >= slots
        ]
        if not candidates:
            return EngineOutcome(409, {"error": "no_eligible_donor_repo"}, {"error": "no_donor"})

        chosen = min(candidates, key=lambda rec: (-rec.idle_surplus, rec.repo_id))
        if donor_id != chosen.repo_id:
            return EngineOutcome(
                400,
                {
                    "error": "donor_policy_violation",
                    "expected_from_repo": chosen.repo_id,
                    "got": donor_id,
                },
                {"error": "bad_donor"},
            )

        conn.execute(
            "UPDATE repos SET runner_slots = runner_slots - ? WHERE repo_id = ?",
            (slots, donor_id),
        )
        conn.execute(
            "UPDATE repos SET runner_slots = runner_slots + ? WHERE repo_id = ?",
            (slots, target),
        )
        conn.execute(
            "UPDATE cve_regressions SET status = ? WHERE cve_id = ?",
            (RegressionStage.VERIFIED.value, cve_id),
        )
        conn.execute(
            "INSERT INTO runner_reallocations(wave_num, cve_id, from_repo, to_repo, slots) VALUES (?, ?, ?, ?, ?)",
            (wave, cve_id, donor_id, target, slots),
        )
        payload = {
            "cve_id": cve_id,
            "from_repo": donor_id,
            "to_repo": target,
            "slots": slots,
            "status": RegressionStage.VERIFIED.value,
        }
        return EngineOutcome(
            200,
            payload,
            {"cve_id": cve_id, "from_repo": donor_id, "to_repo": target},
        )

    def op_advance_wave(self, conn: sqlite3.Connection, meta: dict[str, str], _body: dict) -> EngineOutcome:
        wave = int(meta["current_wave"])
        if self._wave_status(meta) is not WaveStatus.ACTIVE:
            return EngineOutcome(
                200,
                {"wave": wave, "converged": True, "already_converged": True},
                {"converged": True},
            )

        unresolved = int(
            conn.execute(
                "SELECT COUNT(*) FROM cve_regressions WHERE wave_num = ? AND status != ?",
                (wave, RegressionStage.VERIFIED.value),
            ).fetchone()[0]
        )
        starved = int(
            conn.execute("SELECT COUNT(*) FROM repos WHERE required_slots > runner_slots").fetchone()[0]
        )
        if unresolved > 0 or starved > 0:
            return EngineOutcome(
                409,
                {
                    "error": "wave_not_ready",
                    "unresolved_cves": unresolved,
                    "starved_repos": starved,
                },
                {"error": "not_ready"},
            )

        if wave < MAX_WAVES:
            nxt = wave + 1
            self._write_meta(conn, "current_wave", str(nxt))
            conn.execute("UPDATE cve_regressions SET unlocked = 1 WHERE wave_num = ?", (nxt,))
            unlocked_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM cve_regressions WHERE wave_num = ?", (nxt,)
                ).fetchone()[0]
            )
            payload = {
                "advanced_from_wave": wave,
                "advanced_to_wave": nxt,
                "new_regressions_unlocked": unlocked_cnt,
                "converged": False,
            }
            return EngineOutcome(200, payload, {"advanced_to_wave": nxt, "converged": False})

        self._write_meta(conn, "converged", "1")
        return EngineOutcome(
            200,
            {"wave": wave, "converged": True, "new_regressions_unlocked": 0},
            {"converged": True},
        )

    def op_convergence_gate(self, conn: sqlite3.Connection, meta: dict[str, str], _body: dict) -> EngineOutcome:
        wave = int(meta["current_wave"])
        unresolved = int(
            conn.execute(
                "SELECT COUNT(*) FROM cve_regressions WHERE status != ?",
                (RegressionStage.VERIFIED.value,),
            ).fetchone()[0]
        )
        starved = int(
            conn.execute("SELECT COUNT(*) FROM repos WHERE required_slots > runner_slots").fetchone()[0]
        )
        is_conv = meta["converged"] == "1"
        ready = is_conv and unresolved == 0 and starved == 0
        payload = {
            "current_wave": wave,
            "converged": is_conv,
            "unresolved_cves": unresolved,
            "starved_repos": starved,
            "ready_to_release": ready,
        }
        return EngineOutcome(200, payload, {"ready_to_release": ready})

    def op_release_wave(self, conn: sqlite3.Connection, meta: dict[str, str], _body: dict) -> EngineOutcome:
        if meta["converged"] != "1":
            return EngineOutcome(
                409,
                {"error": "cannot_release_before_convergence"},
                {"error": "not_converged"},
            )
        digest = self._digest_for_release(conn)
        self._write_meta(conn, "released", "1")
        self._write_meta(conn, "release_digest", digest)
        cur = conn.execute(
            "SELECT wave_num, cve_id, from_repo, to_repo, slots "
            "FROM runner_reallocations ORDER BY wave_num, cve_id"
        )
        reallocs = [
            {
                "wave": int(r["wave_num"]),
                "cve_id": r["cve_id"],
                "from_repo": r["from_repo"],
                "to_repo": r["to_repo"],
                "slots": int(r["slots"]),
            }
            for r in cur.fetchall()
        ]
        payload = {
            "release_id": RELEASE_ID,
            "waves_completed": MAX_WAVES,
            "total_runner_slots": TOTAL_RUNNER_SLOTS,
            "reallocations_executed": reallocs,
            "final_repos": self._repo_slot_map(conn),
            "converged": True,
            "release_digest": digest,
        }
        return EngineOutcome(200, payload, {"released": True, "release_digest": digest})
