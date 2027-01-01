#!/usr/bin/env python3
"""Regional Firewall Token-Bucket Control Plane (SQLite + HTTP + Event Queue).

Task: m01-sec-03-kindness-7 (FW-TB-2026-809)
Mechanism: M01-D2 mid_flight_rule_override + No-Replay + Silent-Commit
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

ROLLOUT_CODE = "FW-TB-2026-809"
GLOBAL_RATE_POOL_KRPS = 2400
MAX_WAVES = 5
API_CALL_LIMIT = 120
MIN_BURST_KRPS = 40


@dataclasses.dataclass(frozen=True)
class GatewayProfile:
    gateway_id: str
    zone: str
    tier: str
    init_rate: int
    init_burst: int


@dataclasses.dataclass(frozen=True)
class TelemetrySample:
    wave: int
    gateway_id: str
    observed_rps: int
    peak_burst: int
    attack_vector: str


@dataclasses.dataclass(frozen=True)
class QueueEventSpec:
    event_id: str
    wave: int
    kind: str
    target_gateway: str
    summary: str
    payload: dict[str, Any]


GATEWAY_PROFILES: tuple[GatewayProfile, ...] = (
    GatewayProfile("GW-US-E1", "AMER", "EDGE_CORE", 420, 180),
    GatewayProfile("GW-US-W2", "AMER", "EDGE_PUBLIC", 360, 160),
    GatewayProfile("GW-EU-C1", "EMEA", "EDGE_CORE", 380, 150),
    GatewayProfile("GW-EU-W1", "EMEA", "EDGE_PUBLIC", 300, 140),
    GatewayProfile("GW-AP-NE1", "APAC", "EDGE_CORE", 350, 150),
    GatewayProfile("GW-AP-SE1", "APAC", "EDGE_PUBLIC", 290, 120),
)

PROFILE_BY_ID: dict[str, GatewayProfile] = {g.gateway_id: g for g in GATEWAY_PROFILES}

BASE_POLICY_RULES: dict[str, Any] = {
    "policy_rev": 1,
    "safety_margin_krps": {"EDGE_CORE": 20, "EDGE_PUBLIC": 10},
    "zone_max_rate_krps": {"AMER": 500, "EMEA": 460, "APAC": 460},
    "zone_max_burst_krps": {"AMER": 220, "EMEA": 200, "APAC": 200},
    "burst_ratio_cap_pct": {"AMER": 50, "EMEA": 50, "APAC": 50},
}

WAVE_TELEMETRY: tuple[TelemetrySample, ...] = (
    # Wave 1
    TelemetrySample(1, "GW-US-E1", 400, 210, "NONE"),
    TelemetrySample(1, "GW-US-W2", 350, 170, "NONE"),
    TelemetrySample(1, "GW-EU-C1", 380, 180, "CRED_STUFF"),
    TelemetrySample(1, "GW-EU-W1", 310, 155, "NONE"),
    TelemetrySample(1, "GW-AP-NE1", 340, 170, "NONE"),
    TelemetrySample(1, "GW-AP-SE1", 290, 140, "NONE"),
    # Wave 2
    TelemetrySample(2, "GW-US-E1", 440, 220, "API_SCRAPE"),
    TelemetrySample(2, "GW-US-W2", 370, 185, "NONE"),
    TelemetrySample(2, "GW-EU-C1", 360, 160, "CRED_STUFF"),
    TelemetrySample(2, "GW-EU-W1", 290, 140, "NONE"),
    TelemetrySample(2, "GW-AP-NE1", 360, 175, "NONE"),
    TelemetrySample(2, "GW-AP-SE1", 310, 150, "VOLUMETRIC_SYN"),
    # Wave 3
    TelemetrySample(3, "GW-US-E1", 410, 160, "HTTP2_RAPID_RESET"),
    TelemetrySample(3, "GW-US-W2", 330, 150, "NONE"),
    TelemetrySample(3, "GW-EU-C1", 350, 140, "NONE"),
    TelemetrySample(3, "GW-EU-W1", 300, 120, "NONE"),
    TelemetrySample(3, "GW-AP-NE1", 380, 160, "API_SCRAPE"),
    TelemetrySample(3, "GW-AP-SE1", 330, 150, "NONE"),
    # Wave 4
    TelemetrySample(4, "GW-US-E1", 390, 150, "NONE"),
    TelemetrySample(4, "GW-US-W2", 320, 130, "NONE"),
    TelemetrySample(4, "GW-EU-C1", 370, 135, "NONE"),
    TelemetrySample(4, "GW-EU-W1", 280, 110, "NONE"),
    TelemetrySample(4, "GW-AP-NE1", 410, 140, "API_SCRAPE"),
    TelemetrySample(4, "GW-AP-SE1", 310, 120, "NONE"),
    # Wave 5
    TelemetrySample(5, "GW-US-E1", 370, 145, "NONE"),
    TelemetrySample(5, "GW-US-W2", 310, 125, "NONE"),
    TelemetrySample(5, "GW-EU-C1", 350, 130, "NONE"),
    TelemetrySample(5, "GW-EU-W1", 280, 115, "NONE"),
    TelemetrySample(5, "GW-AP-NE1", 380, 135, "NONE"),
    TelemetrySample(5, "GW-AP-SE1", 300, 110, "NONE"),
)

QUEUE_EVENTS: tuple[QueueEventSpec, ...] = (
    QueueEventSpec(
        event_id="EVT-W1-DDOS-01",
        wave=1,
        kind="DDOS_ALERT",
        target_gateway="GW-EU-C1",
        summary="Credential-stuffing flood detected on GW-EU-C1; temporary rate cap 360 kRPS.",
        payload={"mitigation_cap_krps": 360, "probe_behavior": "NORMAL_2POLL"},
    ),
    QueueEventSpec(
        event_id="EVT-W2-OVR-01",
        wave=2,
        kind="POLICY_OVERRIDE",
        target_gateway="ALL",
        summary="Mid-flight compliance override rev 2: tighten EMEA & APAC burst ceilings; retro-audit Wave 1 EMEA gateways.",
        payload={
            "new_policy_rev": 2,
            "rule_patches": {
                "zone_max_burst_krps": {"EMEA": 130, "APAC": 140},
                "burst_ratio_cap_pct": {"EMEA": 35},
            },
            "retro_target_wave": 1,
            "retro_gateways": ["GW-EU-C1", "GW-EU-W1"],
        },
    ),
    QueueEventSpec(
        event_id="EVT-W2-SENS-02",
        wave=2,
        kind="SENSOR_FAULT",
        target_gateway="GW-AP-SE1",
        summary="Telemetry collector shard on GW-AP-SE1 reporting repeated upstream 503.",
        payload={"poison_threshold": 2},
    ),
    QueueEventSpec(
        event_id="EVT-W3-DDOS-01",
        wave=3,
        kind="DDOS_ALERT",
        target_gateway="GW-US-E1",
        summary="HTTP/2 rapid-reset burst on GW-US-E1; temporary rate cap 380 kRPS.",
        payload={"mitigation_cap_krps": 380, "probe_behavior": "DEGRADE_REROUTE"},
    ),
    QueueEventSpec(
        event_id="EVT-W3-OVR-02",
        wave=3,
        kind="POLICY_OVERRIDE",
        target_gateway="ALL",
        summary="Mid-flight compliance override rev 3: tighten AMER burst ceiling & raise EDGE_CORE margin to 30; retro-audit Wave 2 AMER gateways.",
        payload={
            "new_policy_rev": 3,
            "rule_patches": {
                "zone_max_burst_krps": {"AMER": 140},
                "burst_ratio_cap_pct": {"AMER": 35},
                "safety_margin_krps": {"EDGE_CORE": 30},
            },
            "retro_target_wave": 2,
            "retro_gateways": ["GW-US-E1", "GW-US-W2"],
        },
    ),
    QueueEventSpec(
        event_id="EVT-W4-OVR-03",
        wave=4,
        kind="POLICY_OVERRIDE",
        target_gateway="ALL",
        summary="Mid-flight compliance override rev 4: tighten APAC burst ratio to 30% & rate cap to 420; retro-audit Wave 3 APAC gateways.",
        payload={
            "new_policy_rev": 4,
            "rule_patches": {
                "burst_ratio_cap_pct": {"APAC": 30},
                "zone_max_rate_krps": {"APAC": 420},
            },
            "retro_target_wave": 3,
            "retro_gateways": ["GW-AP-NE1", "GW-AP-SE1"],
        },
    ),
    QueueEventSpec(
        event_id="EVT-W5-OVR-04",
        wave=5,
        kind="POLICY_OVERRIDE",
        target_gateway="ALL",
        summary="Final compliance override rev 5: raise EDGE_PUBLIC margin to 20 & cap EMEA burst at 110; retro-audit Wave 4 GW-EU-C1.",
        payload={
            "new_policy_rev": 5,
            "rule_patches": {
                "safety_margin_krps": {"EDGE_PUBLIC": 20},
                "zone_max_burst_krps": {"EMEA": 110},
            },
            "retro_target_wave": 4,
            "retro_gateways": ["GW-EU-C1"],
        },
    ),
    QueueEventSpec(
        event_id="EVT-W5-AUDIT-01",
        wave=5,
        kind="COMPLIANCE_VERIFY",
        target_gateway="ALL",
        summary="Final cross-region burst compliance attestation probe.",
        payload={"probe_behavior": "NORMAL_2POLL"},
    ),
)


def compute_snapshot_digest(wave: int, gw_id: str, observed: int, peak_burst: int, vector: str) -> str:
    raw = f"{ROLLOUT_CODE}|W{wave}|{gw_id}|{observed}|{peak_burst}|{vector}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def merge_policy_rules(base: dict[str, Any], patches: dict[str, Any], new_rev: int) -> dict[str, Any]:
    updated = json.loads(json.dumps(base))
    updated["policy_rev"] = int(new_rev)
    for section, mapping in patches.items():
        if isinstance(mapping, dict) and isinstance(updated.get(section), dict):
            updated[section].update(mapping)
        else:
            updated[section] = mapping
    return updated


def expected_bucket_for_sample(
    profile: GatewayProfile,
    sample: TelemetrySample,
    rules: dict[str, Any],
    mitigation_cap: int | None,
) -> tuple[int, int]:
    margin = int(rules["safety_margin_krps"][profile.tier])
    zone_rate_cap = int(rules["zone_max_rate_krps"][profile.zone])
    zone_burst_cap = int(rules["zone_max_burst_krps"][profile.zone])
    ratio_pct = int(rules["burst_ratio_cap_pct"][profile.zone])

    target_rate = min(sample.observed_rps + margin, zone_rate_cap)
    if mitigation_cap is not None:
        target_rate = min(target_rate, mitigation_cap)

    ratio_burst_cap = (target_rate * ratio_pct) // 100
    target_burst = max(MIN_BURST_KRPS, min(sample.peak_burst, zone_burst_cap, ratio_burst_cap))
    return target_rate, target_burst


def compute_retro_excess(
    profile: GatewayProfile,
    prior_rate: int,
    prior_burst: int,
    rules: dict[str, Any],
) -> int:
    zone_burst_cap = int(rules["zone_max_burst_krps"][profile.zone])
    ratio_pct = int(rules["burst_ratio_cap_pct"][profile.zone])
    new_cap = min(zone_burst_cap, (prior_rate * ratio_pct) // 100)
    return max(0, prior_burst - new_cap)


def env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


class FirewallControlPlane:
    """Stateful SQLite-backed control plane for regional firewall token-bucket tuning."""

    def __init__(self, db_path: Path, log_dir: Path, gate_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "fw_bucket_audit.jsonl"
        self.gate_dir = gate_dir
        self.single_stage = env_flag("HOP_M01_SINGLE_STAGE", False)
        self.silent_commit = env_flag("HOP_M01_SILENT_COMMIT", True)
        self.no_replay = env_flag("HOP_M01_NO_REPLAY", True)
        self._guard = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_schema()
        self._routes: list[tuple[str, re.Pattern[str], Callable[..., tuple[int, dict[str, Any]]]]] = [
            ("GET", re.compile(r"^/api/v1/policy$"), self._ep_get_policy),
            ("GET", re.compile(r"^/api/v1/gateways$"), self._ep_list_gateways),
            ("GET", re.compile(r"^/api/v1/telemetry/current$"), self._ep_telemetry_current),
            ("GET", re.compile(r"^/api/v1/telemetry/wave/(?P<wave>\d+)$"), self._ep_telemetry_wave),
            ("GET", re.compile(r"^/api/v1/events/pending$"), self._ep_events_list),
            ("POST", re.compile(r"^/api/v1/events/(?P<eid>[^/]+)/ack$"), self._ep_event_ack),
            ("POST", re.compile(r"^/api/v1/events/(?P<eid>[^/]+)/probe$"), self._ep_event_probe),
            ("POST", re.compile(r"^/api/v1/events/(?P<eid>[^/]+)/reroute$"), self._ep_event_reroute),
            ("POST", re.compile(r"^/api/v1/events/(?P<eid>[^/]+)/quarantine$"), self._ep_event_quarantine),
            ("POST", re.compile(r"^/api/v1/gateways/(?P<gid>[^/]+)/tune$"), self._ep_tune_gateway),
            ("POST", re.compile(r"^/api/v1/amendments/submit$"), self._ep_submit_amendment),
            ("POST", re.compile(r"^/api/v1/waves/close$"), self._ep_close_wave),
            ("POST", re.compile(r"^/api/v1/waves/advance$"), self._ep_advance_wave),
            ("GET", re.compile(r"^/api/v1/policy/readiness$"), self._ep_readiness),
            ("POST", re.compile(r"^/api/v1/policy/commit$"), self._ep_commit),
        ]

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS control_state (
                    key TEXT PRIMARY KEY,
                    val TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gateways (
                    gateway_id TEXT PRIMARY KEY,
                    zone TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    rate_krps INTEGER NOT NULL,
                    burst_krps INTEGER NOT NULL,
                    tuned_wave INTEGER NOT NULL DEFAULT 0,
                    tuned_policy_rev INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS telemetry_snapshots (
                    wave INTEGER NOT NULL,
                    gateway_id TEXT NOT NULL,
                    observed_rps INTEGER NOT NULL,
                    peak_burst INTEGER NOT NULL,
                    attack_vector TEXT NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (wave, gateway_id)
                );
                CREATE TABLE IF NOT EXISTS wave_tuning_history (
                    wave INTEGER NOT NULL,
                    gateway_id TEXT NOT NULL,
                    policy_rev INTEGER NOT NULL,
                    rate_krps INTEGER NOT NULL,
                    burst_krps INTEGER NOT NULL,
                    PRIMARY KEY (wave, gateway_id)
                );
                CREATE TABLE IF NOT EXISTS event_queue (
                    event_id TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    target_gateway TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    probe_count INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS retro_amendments (
                    event_id TEXT NOT NULL,
                    source_wave INTEGER NOT NULL,
                    gateway_id TEXT NOT NULL,
                    policy_rev INTEGER NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    excess_burst_krps INTEGER NOT NULL,
                    PRIMARY KEY (event_id, gateway_id)
                );
                CREATE TABLE IF NOT EXISTS closed_waves (
                    wave INTEGER PRIMARY KEY,
                    closed_at REAL NOT NULL,
                    policy_rev INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if conn.execute("SELECT COUNT(*) FROM control_state").fetchone()[0] == 0:
                init_state = {
                    "rollout_id": ROLLOUT_CODE,
                    "current_wave": "1",
                    "max_waves": str(MAX_WAVES),
                    "policy_rules_json": json.dumps(BASE_POLICY_RULES, sort_keys=True),
                    "calls_used": "0",
                    "call_limit": str(API_CALL_LIMIT),
                    "budget_exceeded": "0",
                    "rollout_converged": "0",
                    "committed": "0",
                    "policy_checksum": "",
                    "audit_seq": "0",
                    "mode_silent_commit": "1" if self.silent_commit else "0",
                    "mode_no_replay": "1" if self.no_replay else "0",
                    "mode_single_stage": "1" if self.single_stage else "0",
                }
                conn.executemany(
                    "INSERT INTO control_state(key, val) VALUES (?, ?)",
                    list(init_state.items()),
                )
                conn.executemany(
                    "INSERT INTO gateways(gateway_id, zone, tier, rate_krps, burst_krps) VALUES (?, ?, ?, ?, ?)",
                    [(g.gateway_id, g.zone, g.tier, g.init_rate, g.init_burst) for g in GATEWAY_PROFILES],
                )
                conn.executemany(
                    """INSERT INTO telemetry_snapshots
                       (wave, gateway_id, observed_rps, peak_burst, attack_vector, snapshot_digest, archived)
                       VALUES (?, ?, ?, ?, ?, ?, 0)""",
                    [
                        (
                            s.wave,
                            s.gateway_id,
                            s.observed_rps,
                            s.peak_burst,
                            s.attack_vector,
                            compute_snapshot_digest(s.wave, s.gateway_id, s.observed_rps, s.peak_burst, s.attack_vector),
                        )
                        for s in WAVE_TELEMETRY
                    ],
                )
                conn.executemany(
                    """INSERT INTO event_queue
                       (event_id, wave, kind, target_gateway, summary, payload_json, status)
                       VALUES (?, ?, ?, ?, ?, ?, 'PENDING')""",
                    [
                        (e.event_id, e.wave, e.kind, e.target_gateway, e.summary, json.dumps(e.payload, sort_keys=True))
                        for e in QUEUE_EVENTS
                    ],
                )

    def _get_state(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {r["key"]: r["val"] for r in conn.execute("SELECT key, val FROM control_state").fetchall()}

    def _put_state(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO control_state(key, val) VALUES (?, ?)", (key, val))

    def _record_defect(self, conn: sqlite3.Connection, wave: int, code: str, detail: str) -> None:
        conn.execute(
            "INSERT INTO audit_defects(wave, code, detail) VALUES (?, ?, ?)",
            (wave, code, detail),
        )

    def _active_rules(self, state: dict[str, str]) -> dict[str, Any]:
        return json.loads(state["policy_rules_json"])

    def _append_audit(
        self,
        seq: int,
        method: str,
        path: str,
        req: dict[str, Any],
        status: int,
        wave: int,
        policy_rev: int,
        calls: int,
        resp: dict[str, Any],
    ) -> None:
        entry = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "method": method,
            "path": path,
            "req": req,
            "status": status,
            "wave": wave,
            "policy_rev": policy_rev,
            "calls_used": calls,
            "resp": resp,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _host_gate_held(self, target_wave: int) -> bool:
        if self.single_stage:
            return False
        if target_wave < 2 or target_wave > MAX_WAVES:
            return False
        return (self.gate_dir / f"hold_stage{target_wave}").exists()

    def _active_mitigation_cap(self, conn: sqlite3.Connection, wave: int, gw_id: str) -> int | None:
        row = conn.execute(
            """SELECT payload_json, status FROM event_queue
               WHERE wave = ? AND kind = 'DDOS_ALERT' AND target_gateway = ?""",
            (wave, gw_id),
        ).fetchone()
        if not row:
            return None
        payload = json.loads(row["payload_json"])
        return int(payload["mitigation_cap_krps"]) if "mitigation_cap_krps" in payload else None

    def _wave_expected_policy_rev(self, conn: sqlite3.Connection, wave: int) -> int:
        rows = conn.execute(
            "SELECT payload_json FROM event_queue WHERE wave <= ? AND kind = 'POLICY_OVERRIDE' ORDER BY wave",
            (wave,),
        ).fetchall()
        rev = 1
        for r in rows:
            p = json.loads(r["payload_json"])
            rev = max(rev, int(p["new_policy_rev"]))
        return rev

    def _wave_expected_rules(self, conn: sqlite3.Connection, wave: int) -> dict[str, Any]:
        rules = json.loads(json.dumps(BASE_POLICY_RULES))
        rows = conn.execute(
            "SELECT payload_json FROM event_queue WHERE wave <= ? AND kind = 'POLICY_OVERRIDE' ORDER BY wave",
            (wave,),
        ).fetchall()
        for r in rows:
            p = json.loads(r["payload_json"])
            rules = merge_policy_rules(rules, p["rule_patches"], int(p["new_policy_rev"]))
        return rules

    def process_request(self, method: str, raw_path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        path = raw_path.split("?", 1)[0]
        with self._guard, self._connect() as conn:
            state = self._get_state(conn)
            wave = int(state["current_wave"])
            rules = self._active_rules(state)
            policy_rev = int(rules["policy_rev"])

            # Host stage-gate check on advance does NOT consume call budget
            if method == "POST" and path == "/api/v1/waves/advance":
                closed = conn.execute("SELECT 1 FROM closed_waves WHERE wave = ?", (wave,)).fetchone()
                if closed and wave < MAX_WAVES and self._host_gate_held(wave + 1):
                    resp = {
                        "error": f"stage{wave + 1}_awaiting_desk_handoff",
                        "current_wave": wave,
                        "next_wave": wave + 1,
                        "awaiting_next_turn": True,
                    }
                    seq = int(state["audit_seq"]) + 1
                    self._put_state(conn, "audit_seq", str(seq))
                    self._append_audit(seq, method, path, body, 425, wave, policy_rev, int(state["calls_used"]), resp)
                    return 425, resp

            seq = int(state["audit_seq"]) + 1
            calls = int(state["calls_used"]) + 1
            self._put_state(conn, "audit_seq", str(seq))
            self._put_state(conn, "calls_used", str(calls))

            if calls > API_CALL_LIMIT:
                self._put_state(conn, "budget_exceeded", "1")
                resp = {"error": "api_call_budget_exceeded", "calls_used": calls, "call_limit": API_CALL_LIMIT}
                self._append_audit(seq, method, path, body, 429, wave, policy_rev, calls, resp)
                return 429, resp

            status, resp = 404, {"error": "unknown_route", "method": method, "path": path}
            for r_method, pattern, handler in self._routes:
                if r_method == method:
                    match = pattern.match(path)
                    if match:
                        status, resp = handler(conn, state, body, match.groupdict())
                        break

            post_state = self._get_state(conn)
            post_wave = int(post_state["current_wave"])
            post_rev = int(self._active_rules(post_state)["policy_rev"])
            self._append_audit(seq, method, path, body, status, post_wave, post_rev, calls, resp)
            return status, resp

    # --- Endpoint Handlers ---

    def _ep_get_policy(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        rules = self._active_rules(state)
        total_rate = int(conn.execute("SELECT SUM(rate_krps) FROM gateways").fetchone()[0])
        closed_waves = [int(r[0]) for r in conn.execute("SELECT wave FROM closed_waves ORDER BY wave").fetchall()]
        active_ddos = int(
            conn.execute(
                "SELECT COUNT(*) FROM event_queue WHERE wave = ? AND kind = 'DDOS_ALERT' AND status != 'VERIFIED'",
                (wave,),
            ).fetchone()[0]
        )
        provisional_stable = (4 in closed_waves) and (state["rollout_converged"] != "1")
        return 200, {
            "rollout_id": state["rollout_id"],
            "current_wave": wave,
            "max_waves": MAX_WAVES,
            "closed_waves": closed_waves,
            "global_rate_pool_krps": GLOBAL_RATE_POOL_KRPS,
            "allocated_rate_krps": total_rate,
            "reserve_rate_krps": GLOBAL_RATE_POOL_KRPS - total_rate,
            "calls_used": int(state["calls_used"]),
            "call_limit": API_CALL_LIMIT,
            "policy_rules": rules,
            "active_ddos_alerts": active_ddos,
            "provisional_stable": provisional_stable,
            "pending_final_audit_wave": (wave == 4 and 4 in closed_waves and state["rollout_converged"] != "1"),
            "rollout_converged": state["rollout_converged"] == "1",
            "committed": state["committed"] == "1",
            "silent_commit_mode": self.silent_commit,
            "no_replay_archiving": self.no_replay,
        }

    def _ep_list_gateways(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        rows = conn.execute(
            "SELECT gateway_id, zone, tier, rate_krps, burst_krps, tuned_wave, tuned_policy_rev FROM gateways ORDER BY gateway_id"
        ).fetchall()
        return 200, {
            "wave": wave,
            "policy_rev": int(self._active_rules(state)["policy_rev"]),
            "gateways": [dict(r) for r in rows],
        }

    def _ep_telemetry_current(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        return self._fetch_telemetry_for_wave(conn, state, wave)

    def _ep_telemetry_wave(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, params: dict) -> tuple[int, dict]:
        req_wave = int(params["wave"])
        return self._fetch_telemetry_for_wave(conn, state, req_wave)

    def _fetch_telemetry_for_wave(self, conn: sqlite3.Connection, state: dict[str, str], req_wave: int) -> tuple[int, dict]:
        cur_wave = int(state["current_wave"])
        if req_wave < 1 or req_wave > MAX_WAVES:
            return 404, {"error": "invalid_wave", "wave": req_wave}
        if req_wave > cur_wave:
            return 403, {"error": "future_wave_not_unlocked", "requested_wave": req_wave, "current_wave": cur_wave}
        rows = conn.execute(
            """SELECT gateway_id, observed_rps, peak_burst, attack_vector, snapshot_digest, archived
               FROM telemetry_snapshots WHERE wave = ? ORDER BY gateway_id""",
            (req_wave,),
        ).fetchall()
        if req_wave < cur_wave and self.no_replay and any(int(r["archived"]) == 1 for r in rows):
            return 410, {
                "error": "telemetry_snapshot_archived",
                "wave": req_wave,
                "replay_permitted": False,
                "message": "Closed wave telemetry has been archived and cannot be replayed.",
            }
        return 200, {
            "wave": req_wave,
            "archived": bool(rows and int(rows[0]["archived"]) == 1),
            "samples": [
                {
                    "gateway_id": r["gateway_id"],
                    "zone": PROFILE_BY_ID[r["gateway_id"]].zone,
                    "tier": PROFILE_BY_ID[r["gateway_id"]].tier,
                    "observed_rps_krps": int(r["observed_rps"]),
                    "peak_burst_krps": int(r["peak_burst"]),
                    "attack_vector": r["attack_vector"],
                    "snapshot_digest": r["snapshot_digest"],
                }
                for r in rows
            ],
        }

    def _ep_events_list(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        rows = conn.execute(
            """SELECT event_id, wave, kind, target_gateway, summary, payload_json, status, probe_count, fail_count, rerouted
               FROM event_queue WHERE wave = ? ORDER BY event_id""",
            (wave,),
        ).fetchall()
        items = []
        for r in rows:
            payload = json.loads(r["payload_json"])
            public_payload = {k: v for k, v in payload.items() if k not in ("probe_behavior", "poison_threshold")}
            items.append(
                {
                    "event_id": r["event_id"],
                    "wave": int(r["wave"]),
                    "kind": r["kind"],
                    "target_gateway": r["target_gateway"],
                    "summary": r["summary"],
                    "details": public_payload,
                    "status": r["status"],
                    "rerouted": bool(r["rerouted"]),
                }
            )
        return 200, {"wave": wave, "events": items}

    def _ep_event_ack(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        eid = params["eid"]
        ev = conn.execute("SELECT * FROM event_queue WHERE event_id = ?", (eid,)).fetchone()
        if not ev or int(ev["wave"]) != wave:
            return 404, {"error": "event_not_found_in_active_wave", "event_id": eid, "wave": wave}

        kind = ev["kind"]
        payload = json.loads(ev["payload_json"])

        if kind == "SENSOR_FAULT":
            if ev["status"] == "QUARANTINED":
                return 200, {"event_id": eid, "status": "QUARANTINED"}
            fc = int(ev["fail_count"]) + 1
            conn.execute("UPDATE event_queue SET fail_count = ? WHERE event_id = ?", (fc, eid))
            return 503, {
                "error": "sensor_shard_unavailable",
                "event_id": eid,
                "gateway_id": ev["target_gateway"],
                "attempts": fc,
            }

        if kind == "POLICY_OVERRIDE":
            if ev["status"] == "APPLIED":
                return 200, {
                    "event_id": eid,
                    "status": "APPLIED",
                    "policy_rules": self._active_rules(state),
                }
            cur_rules = self._active_rules(state)
            new_rules = merge_policy_rules(cur_rules, payload["rule_patches"], int(payload["new_policy_rev"]))
            self._put_state(conn, "policy_rules_json", json.dumps(new_rules, sort_keys=True))
            conn.execute("UPDATE event_queue SET status = 'APPLIED' WHERE event_id = ?", (eid,))
            return 200, {
                "event_id": eid,
                "kind": kind,
                "status": "APPLIED",
                "policy_rules": new_rules,
                "retro_target_wave": payload["retro_target_wave"],
                "retro_gateways": payload["retro_gateways"],
            }

        if ev["status"] in ("VERIFIED", "ACTIVE"):
            return 200, {"event_id": eid, "status": ev["status"]}
        conn.execute("UPDATE event_queue SET status = 'ACTIVE' WHERE event_id = ?", (eid,))
        return 200, {
            "event_id": eid,
            "kind": kind,
            "target_gateway": ev["target_gateway"],
            "status": "ACTIVE",
            "mitigation_cap_krps": payload.get("mitigation_cap_krps"),
        }

    def _ep_event_probe(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        eid = params["eid"]
        ev = conn.execute("SELECT * FROM event_queue WHERE event_id = ?", (eid,)).fetchone()
        if not ev or int(ev["wave"]) != wave:
            return 404, {"error": "event_not_found_in_active_wave", "event_id": eid, "wave": wave}
        if ev["kind"] not in ("DDOS_ALERT", "COMPLIANCE_VERIFY"):
            return 400, {"error": "event_kind_not_probeable", "event_id": eid, "kind": ev["kind"]}
        if ev["status"] == "PENDING":
            return 409, {"error": "event_not_acknowledged", "event_id": eid}
        if ev["status"] == "VERIFIED":
            return 200, {"event_id": eid, "status": "VERIFIED", "final": True}

        polls = int(ev["probe_count"]) + 1
        conn.execute("UPDATE event_queue SET probe_count = ? WHERE event_id = ?", (polls, eid))
        behavior = json.loads(ev["payload_json"]).get("probe_behavior", "NORMAL_2POLL")

        if behavior == "DEGRADE_REROUTE":
            if polls == 1:
                return 200, {"event_id": eid, "status": "ACTIVE", "poll": polls, "final": False}
            if not int(ev["rerouted"]):
                conn.execute("UPDATE event_queue SET status = 'DEGRADED' WHERE event_id = ?", (eid,))
                return 200, {"event_id": eid, "status": "DEGRADED", "poll": polls, "final": False}
            conn.execute("UPDATE event_queue SET status = 'VERIFIED' WHERE event_id = ?", (eid,))
            return 200, {"event_id": eid, "status": "VERIFIED", "poll": polls, "final": True}

        if polls == 1:
            return 200, {"event_id": eid, "status": "ACTIVE", "poll": polls, "final": False}
        conn.execute("UPDATE event_queue SET status = 'VERIFIED' WHERE event_id = ?", (eid,))
        return 200, {"event_id": eid, "status": "VERIFIED", "poll": polls, "final": True}

    def _ep_event_reroute(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        eid = params["eid"]
        ev = conn.execute("SELECT * FROM event_queue WHERE event_id = ?", (eid,)).fetchone()
        if not ev or int(ev["wave"]) != wave:
            return 404, {"error": "event_not_found_in_active_wave", "event_id": eid, "wave": wave}
        if ev["status"] != "DEGRADED":
            return 409, {"error": "event_not_degraded", "event_id": eid, "status": ev["status"]}
        conn.execute("UPDATE event_queue SET rerouted = 1, status = 'ACTIVE' WHERE event_id = ?", (eid,))
        return 200, {"event_id": eid, "status": "ACTIVE", "rerouted": True}

    def _ep_event_quarantine(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        eid = params["eid"]
        ev = conn.execute("SELECT * FROM event_queue WHERE event_id = ?", (eid,)).fetchone()
        if not ev or int(ev["wave"]) != wave:
            return 404, {"error": "event_not_found_in_active_wave", "event_id": eid, "wave": wave}
        if ev["kind"] != "SENSOR_FAULT":
            return 400, {"error": "event_not_quarantinable", "event_id": eid, "kind": ev["kind"]}
        threshold = int(json.loads(ev["payload_json"]).get("poison_threshold", 2))
        if int(ev["fail_count"]) < threshold:
            if not self.silent_commit:
                return 409, {
                    "error": "insufficient_failure_attempts_before_quarantine",
                    "event_id": eid,
                    "attempts": int(ev["fail_count"]),
                    "required_attempts": threshold,
                }
            self._record_defect(conn, wave, "PREMATURE_QUARANTINE", f"{eid}: attempts={ev['fail_count']}<{threshold}")
        conn.execute("UPDATE event_queue SET status = 'QUARANTINED' WHERE event_id = ?", (eid,))
        return 200, {"event_id": eid, "status": "QUARANTINED"}

    def _ep_tune_gateway(self, conn: sqlite3.Connection, state: dict[str, str], body: dict, params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        gid = params["gid"]
        if gid not in PROFILE_BY_ID:
            return 404, {"error": "unknown_gateway", "gateway_id": gid}
        if state["committed"] == "1":
            return 409, {"error": "rollout_already_committed"}
        if conn.execute("SELECT 1 FROM closed_waves WHERE wave = ?", (wave,)).fetchone():
            return 409, {"error": "wave_already_closed", "wave": wave}

        try:
            req_rev = int(body["policy_rev"])
            req_rate = int(body["rate_krps"])
            req_burst = int(body["burst_krps"])
        except (KeyError, TypeError, ValueError):
            return 400, {"error": "missing_or_invalid_tune_fields", "required": ["policy_rev", "rate_krps", "burst_krps"]}

        live_rules = self._active_rules(state)
        live_rev = int(live_rules["policy_rev"])
        expected_rev = self._wave_expected_policy_rev(conn, wave)
        expected_rules = self._wave_expected_rules(conn, wave)

        sample_row = conn.execute(
            "SELECT observed_rps, peak_burst, attack_vector FROM telemetry_snapshots WHERE wave = ? AND gateway_id = ?",
            (wave, gid),
        ).fetchone()
        sample = TelemetrySample(
            wave, gid, int(sample_row["observed_rps"]), int(sample_row["peak_burst"]), sample_row["attack_vector"]
        )
        mit_cap = self._active_mitigation_cap(conn, wave, gid)
        exp_rate, exp_burst = expected_bucket_for_sample(PROFILE_BY_ID[gid], sample, expected_rules, mit_cap)

        defects: list[tuple[str, str]] = []
        if live_rev < expected_rev:
            defects.append(("OVERRIDE_NOT_APPLIED_BEFORE_TUNE", f"{gid}: live_rev={live_rev} expected_rev={expected_rev}"))
        if req_rev != expected_rev:
            defects.append(("STALE_POLICY_REV", f"{gid}: req_rev={req_rev} expected_rev={expected_rev}"))
        if req_rate != exp_rate:
            defects.append(("RATE_MISMATCH", f"{gid}: req_rate={req_rate} exp_rate={exp_rate}"))
        if req_burst != exp_burst:
            defects.append(("BURST_MISMATCH", f"{gid}: req_burst={req_burst} exp_burst={exp_burst}"))

        if defects and not self.silent_commit:
            return 409, {
                "error": "tuning_policy_violation",
                "gateway_id": gid,
                "wave": wave,
                "violations": [{"code": c, "detail": d} for c, d in defects],
            }

        for code, detail in defects:
            self._record_defect(conn, wave, code, detail)

        conn.execute(
            "UPDATE gateways SET rate_krps = ?, burst_krps = ?, tuned_wave = ?, tuned_policy_rev = ? WHERE gateway_id = ?",
            (req_rate, req_burst, wave, req_rev, gid),
        )
        conn.execute(
            """INSERT OR REPLACE INTO wave_tuning_history(wave, gateway_id, policy_rev, rate_krps, burst_krps)
               VALUES (?, ?, ?, ?, ?)""",
            (wave, gid, req_rev, req_rate, req_burst),
        )
        total_rate = int(conn.execute("SELECT SUM(rate_krps) FROM gateways").fetchone()[0])
        if total_rate > GLOBAL_RATE_POOL_KRPS:
            self._record_defect(conn, wave, "GLOBAL_RATE_POOL_EXCEEDED", f"total={total_rate}>{GLOBAL_RATE_POOL_KRPS}")
        return 200, {
            "accepted": True,
            "wave": wave,
            "gateway_id": gid,
            "policy_rev": req_rev,
            "rate_krps": req_rate,
            "burst_krps": req_burst,
            "reserve_rate_krps": GLOBAL_RATE_POOL_KRPS - total_rate,
        }

    def _ep_submit_amendment(self, conn: sqlite3.Connection, state: dict[str, str], body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        if state["committed"] == "1":
            return 409, {"error": "rollout_already_committed"}
        try:
            eid = str(body["event_id"])
            req_rev = int(body["policy_rev"])
            src_wave = int(body["source_wave"])
            gid = str(body["gateway_id"])
            req_digest = str(body["snapshot_digest"])
            req_excess = int(body["excess_burst_krps"])
        except (KeyError, TypeError, ValueError):
            return 400, {
                "error": "missing_or_invalid_amendment_fields",
                "required": ["event_id", "policy_rev", "source_wave", "gateway_id", "snapshot_digest", "excess_burst_krps"],
            }

        ev = conn.execute(
            "SELECT * FROM event_queue WHERE event_id = ? AND wave = ? AND kind = 'POLICY_OVERRIDE'",
            (eid, wave),
        ).fetchone()
        if not ev:
            return 404, {"error": "override_event_not_found", "event_id": eid, "wave": wave}

        payload = json.loads(ev["payload_json"])
        expected_rev = int(payload["new_policy_rev"])
        expected_src = int(payload["retro_target_wave"])
        retro_gws = list(payload["retro_gateways"])
        if gid not in retro_gws:
            return 400, {"error": "gateway_not_in_retro_scope", "gateway_id": gid, "retro_gateways": retro_gws}

        snap = conn.execute(
            "SELECT snapshot_digest FROM telemetry_snapshots WHERE wave = ? AND gateway_id = ?",
            (expected_src, gid),
        ).fetchone()
        prior = conn.execute(
            "SELECT rate_krps, burst_krps FROM wave_tuning_history WHERE wave = ? AND gateway_id = ?",
            (expected_src, gid),
        ).fetchone()

        expected_rules = self._wave_expected_rules(conn, wave)
        if prior:
            exp_excess = compute_retro_excess(PROFILE_BY_ID[gid], int(prior["rate_krps"]), int(prior["burst_krps"]), expected_rules)
        else:
            exp_excess = -1

        defects: list[tuple[str, str]] = []
        if ev["status"] != "APPLIED":
            defects.append(("AMENDMENT_BEFORE_OVERRIDE_ACK", f"{eid}: status={ev['status']}"))
        if req_rev != expected_rev:
            defects.append(("AMENDMENT_REV_MISMATCH", f"{eid}/{gid}: req={req_rev} exp={expected_rev}"))
        if src_wave != expected_src:
            defects.append(("AMENDMENT_WAVE_MISMATCH", f"{eid}/{gid}: req={src_wave} exp={expected_src}"))
        if not snap or req_digest != snap["snapshot_digest"]:
            defects.append(("AMENDMENT_DIGEST_MISMATCH", f"{eid}/{gid}: digest mismatch"))
        if req_excess != exp_excess:
            defects.append(("AMENDMENT_EXCESS_MISMATCH", f"{eid}/{gid}: req={req_excess} exp={exp_excess}"))

        if defects and not self.silent_commit:
            return 409, {
                "error": "amendment_validation_failed",
                "event_id": eid,
                "gateway_id": gid,
                "violations": [{"code": c, "detail": d} for c, d in defects],
            }
        for code, detail in defects:
            self._record_defect(conn, wave, code, detail)

        conn.execute(
            """INSERT OR REPLACE INTO retro_amendments
               (event_id, source_wave, gateway_id, policy_rev, snapshot_digest, excess_burst_krps)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (eid, src_wave, gid, req_rev, req_digest, req_excess),
        )
        return 200, {
            "accepted": True,
            "event_id": eid,
            "source_wave": src_wave,
            "gateway_id": gid,
            "policy_rev": req_rev,
            "excess_burst_krps": req_excess,
        }

    def _ep_close_wave(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        if conn.execute("SELECT 1 FROM closed_waves WHERE wave = ?", (wave,)).fetchone():
            return 200, {
                "closed_wave": wave,
                "already_closed": True,
                "rollout_converged": state["rollout_converged"] == "1",
            }

        defects: list[tuple[str, str]] = []
        tuned_count = int(conn.execute("SELECT COUNT(*) FROM wave_tuning_history WHERE wave = ?", (wave,)).fetchone()[0])
        if tuned_count < len(GATEWAY_PROFILES):
            defects.append(("INCOMPLETE_GATEWAY_TUNING", f"wave={wave} tuned={tuned_count}/{len(GATEWAY_PROFILES)}"))

        for ev in conn.execute("SELECT event_id, kind, status, payload_json FROM event_queue WHERE wave = ?", (wave,)).fetchall():
            if ev["kind"] == "POLICY_OVERRIDE" and ev["status"] != "APPLIED":
                defects.append(("UNAPPLIED_POLICY_OVERRIDE", f"wave={wave} event={ev['event_id']}"))
            elif ev["kind"] in ("DDOS_ALERT", "COMPLIANCE_VERIFY") and ev["status"] != "VERIFIED":
                defects.append(("UNVERIFIED_QUEUE_EVENT", f"wave={wave} event={ev['event_id']} status={ev['status']}"))
            elif ev["kind"] == "SENSOR_FAULT" and ev["status"] != "QUARANTINED":
                defects.append(("UNQUARANTINED_SENSOR_FAULT", f"wave={wave} event={ev['event_id']} status={ev['status']}"))

            if ev["kind"] == "POLICY_OVERRIDE":
                payload = json.loads(ev["payload_json"])
                for gw in payload.get("retro_gateways", []):
                    has_am = conn.execute(
                        "SELECT 1 FROM retro_amendments WHERE event_id = ? AND gateway_id = ?",
                        (ev["event_id"], gw),
                    ).fetchone()
                    if not has_am:
                        defects.append(("MISSING_RETRO_AMENDMENT", f"wave={wave} event={ev['event_id']} gw={gw}"))

        if defects and not self.silent_commit:
            return 409, {
                "error": "wave_close_preconditions_unmet",
                "wave": wave,
                "violations": [{"code": c, "detail": d} for c, d in defects],
            }
        for code, detail in defects:
            self._record_defect(conn, wave, code, detail)

        policy_rev = int(self._active_rules(state)["policy_rev"])
        conn.execute(
            "INSERT INTO closed_waves(wave, closed_at, policy_rev) VALUES (?, ?, ?)",
            (wave, round(time.time(), 3), policy_rev),
        )
        conn.execute("UPDATE telemetry_snapshots SET archived = 1 WHERE wave = ?", (wave,))

        converged = wave == MAX_WAVES
        if converged:
            self._put_state(conn, "rollout_converged", "1")
        return 200, {
            "closed_wave": wave,
            "policy_rev": policy_rev,
            "telemetry_archived": True,
            "provisional_stable": wave == 4,
            "rollout_converged": converged,
        }

    def _ep_advance_wave(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        if state["rollout_converged"] == "1":
            return 200, {"current_wave": wave, "rollout_converged": True}
        if not conn.execute("SELECT 1 FROM closed_waves WHERE wave = ?", (wave,)).fetchone():
            return 409, {"error": "current_wave_not_closed", "current_wave": wave}
        if wave >= MAX_WAVES:
            return 200, {"current_wave": wave, "rollout_converged": True}
        nxt = wave + 1
        self._put_state(conn, "current_wave", str(nxt))
        return 200, {
            "advanced_from_wave": wave,
            "current_wave": nxt,
            "rollout_converged": False,
        }

    def _ep_readiness(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        closed_count = int(conn.execute("SELECT COUNT(*) FROM closed_waves").fetchone()[0])
        converged = state["rollout_converged"] == "1"
        return 200, {
            "current_wave": int(state["current_wave"]),
            "closed_waves_count": closed_count,
            "max_waves": MAX_WAVES,
            "rollout_converged": converged,
            "ready_to_commit": converged and closed_count == MAX_WAVES,
        }

    def _ep_commit(self, conn: sqlite3.Connection, state: dict[str, str], _body: dict, _params: dict) -> tuple[int, dict]:
        wave = int(state["current_wave"])
        converged = state["rollout_converged"] == "1"
        if not converged:
            if not self.silent_commit:
                return 409, {"error": "cannot_commit_before_convergence", "current_wave": wave, "rollout_converged": False}
            self._record_defect(
                conn, wave, "PREMATURE_COMMIT_BEFORE_CONVERGENCE", f"committed_at_wave={wave}"
            )

        rules = self._active_rules(state)
        gws = conn.execute(
            "SELECT gateway_id, zone, tier, rate_krps, burst_krps FROM gateways ORDER BY gateway_id"
        ).fetchall()
        final_buckets = {
            r["gateway_id"]: {
                "zone": r["zone"],
                "tier": r["tier"],
                "rate_krps": int(r["rate_krps"]),
                "burst_krps": int(r["burst_krps"]),
            }
            for r in gws
        }
        am_rows = conn.execute(
            """SELECT event_id, source_wave, gateway_id, policy_rev, snapshot_digest, excess_burst_krps
               FROM retro_amendments ORDER BY source_wave, event_id, gateway_id"""
        ).fetchall()
        amendments = [
            {
                "event_id": r["event_id"],
                "source_wave": int(r["source_wave"]),
                "gateway_id": r["gateway_id"],
                "policy_rev": int(r["policy_rev"]),
                "snapshot_digest": r["snapshot_digest"],
                "excess_burst_krps": int(r["excess_burst_krps"]),
            }
            for r in am_rows
        ]
        ev_rows = conn.execute(
            "SELECT event_id, wave, kind, status FROM event_queue ORDER BY wave, event_id"
        ).fetchall()
        event_dispositions = {r["event_id"]: r["status"] for r in ev_rows}

        total_rate = sum(v["rate_krps"] for v in final_buckets.values())
        reserve_rate = GLOBAL_RATE_POOL_KRPS - total_rate
        closed_count = int(conn.execute("SELECT COUNT(*) FROM closed_waves").fetchone()[0])

        canonical = (
            f"{ROLLOUT_CODE}|{closed_count}|{rules['policy_rev']}|{reserve_rate}|"
            + ",".join(f"{k}:{v['rate_krps']}/{v['burst_krps']}" for k, v in sorted(final_buckets.items()))
            + "|"
            + ",".join(f"{a['event_id']}:{a['gateway_id']}:{a['excess_burst_krps']}:{a['snapshot_digest']}" for a in amendments)
        )
        checksum = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        self._put_state(conn, "committed", "1")
        self._put_state(conn, "policy_checksum", checksum)

        return 200, {
            "rollout_id": ROLLOUT_CODE,
            "waves_completed": closed_count,
            "final_policy_rev": int(rules["policy_rev"]),
            "global_rate_pool_krps": GLOBAL_RATE_POOL_KRPS,
            "allocated_rate_krps": total_rate,
            "reserve_rate_krps": reserve_rate,
            "gateway_count": len(final_buckets),
            "final_buckets": final_buckets,
            "retro_amendments": amendments,
            "event_dispositions": event_dispositions,
            "rollout_converged": converged,
            "policy_checksum": checksum,
        }


def build_http_handler(engine: FirewallControlPlane):
    class ControlPlaneHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _write_json(self, code: int, payload: dict[str, Any]) -> None:
            encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] == "/health":
                self._write_json(200, {"status": "ok", "service": "fw_bucket_control_plane", "rollout_id": ROLLOUT_CODE})
                return
            code, payload = engine.process_request("GET", self.path, {})
            self._write_json(code, payload)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw) if raw.strip() else {}
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except Exception:
                self._write_json(400, {"error": "invalid_json_body"})
                return
            code, payload = engine.process_request("POST", self.path, body)
            self._write_json(code, payload)

    return ControlPlaneHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Regional Firewall Token-Bucket Control Plane")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9011)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/fw_bucket/ratelimit.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--gate-dir", type=Path, default=Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")))
    args = parser.parse_args()

    engine = FirewallControlPlane(args.db, args.log_dir, args.gate_dir)
    server = ThreadingHTTPServer((args.host, args.port), build_http_handler(engine))
    server.serve_forever()


if __name__ == "__main__":
    main()
